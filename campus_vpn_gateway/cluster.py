"""Host-side OpenSSH and fixed Slurm operations. No remote commands from API input."""
from __future__ import annotations

import hashlib
import json
import re
import shlex
import time
from pathlib import Path

from .config import Refused, private, require, valid_name
from .container import Container, execute

QUEUE = "squeue --me --noheader --format='%i|%T|%M'"
RESOURCES = "sinfo --summarize --noheader --format='%P|%a|%D|%t'"
HEALTH = ("command -v sbatch >/dev/null && command -v squeue >/dev/null && "
          "squeue --me -h >/dev/null && printf 'CVG_READY\\n'")


def from_ssh(alias):
    """Resolve a trusted, existing OpenSSH alias locally, without making a connection."""
    require(valid_name(alias), "Invalid SSH alias")
    fields = {}
    for line in execute(["ssh", "-G", alias]).splitlines():
        key, _, val = line.partition(" ")
        fields.setdefault(key, val)
    require(fields.get("port") == "22" and all(k in fields for k in
            ("hostname", "user", "identityfile")), "Expected a direct SSH port 22 profile")
    return dict(host=fields["hostname"], user=fields["user"], identity=fields["identityfile"])


class Cluster:
    def __init__(self, store, cfg, run=execute):
        self.store, self.cfg, self.run = store, cfg, run
        self.vpn = Container(store, cfg, run)

    def ssh_args(self, interactive=False):
        private(self.cfg.key)
        known = Path.home() / ".ssh" / "known_hosts"
        require(known.is_file(), "Verify the cluster host key independently first")
        proxy = shlex.join(self.vpn.proxy())
        # None of the words in this one fixed ProxyCommand come from a request.
        opts = ["BatchMode=yes", "IdentitiesOnly=yes", "ForwardAgent=no", "ForwardX11=no",
                "ClearAllForwardings=yes", "StrictHostKeyChecking=yes", "UpdateHostKeys=no",
                "ConnectTimeout=15", "ConnectionAttempts=1", "ControlMaster=no", "ControlPath=none",
                "PermitLocalCommand=no", "UserKnownHostsFile=" + str(known),
                "HostKeyAlias=" + self.cfg.host, "ProxyCommand=" + proxy]
        return ["ssh", "-F", "/dev/null", "-tt" if interactive else "-T",
                "-i", str(self.cfg.key), *["-o" + opt for opt in opts],
                "-l", self.cfg.user, self.cfg.host]

    def _remote(self, command, stdin=None):
        return self.run([*self.ssh_args(), command], timeout=35, stdin=stdin)

    def health(self):
        require(self._remote(HEALTH).splitlines()[-1:] == ["CVG_READY"],
                "Slurm query did not confirm readiness")
        return {"ssh": True, "slurm": True}

    def jobs(self):
        # Reading the queue does not imply that a submitted job has finished.
        data = self._remote(QUEUE)
        return {"jobs": self._rows(data, ("id", "state", "elapsed"))}

    def resources(self):
        data = self._remote(RESOURCES)
        return {"partitions": self._rows(data, ("partition", "availability", "nodes", "state"))}

    @staticmethod
    def _rows(output, fields):
        return [dict(zip(fields, line.split("|"))) for line in output.splitlines()
                if line.count("|") == len(fields) - 1][:100]

    def _template(self, name):
        require(valid_name(name) and name in self.cfg.templates, "Template not approved")
        script = self.store.read(name + ".sbatch")
        require(0 < len(script) <= 65536 and script.startswith(b"#!") and b"\0" not in script,
                "Invalid batch script")
        digest = hashlib.sha256(script).hexdigest()
        require(digest == self.cfg.templates[name], "Template changed. Review the new digest")
        return script, digest

    def sync(self, name):
        """Stage one digest-pinned input. Never replace an existing remote file."""
        require(valid_name(name) and name in self.cfg.inputs, "Input not approved")
        data = self.store.read(name + ".input", 16 * 1024 * 1024)
        digest = hashlib.sha256(data).hexdigest()
        require(digest == self.cfg.inputs[name], "Input changed. Review the new digest")
        directory = "cvg-input-" + digest
        path = directory + "/data"
        command = (f"umask 077 && mkdir {directory} && cat > {path} && sha256sum {path}")
        result = self._remote(command, data)
        require(result.split()[:1] == [digest], "Remote input verification failed")
        return {"relative_path": path, "sha256": digest, "bytes": len(data)}

    def submit(self, name, request_id):
        """At most one attempt per ID, including lost replies and process crashes."""
        require(isinstance(request_id, str) and re.fullmatch(r"[a-zA-Z0-9_-]{8,64}", request_id),
                "Provide an 8-64 character request ID")
        script, digest = self._template(name)
        file = "request-" + request_id + ".json"
        if (self.store.root / file).exists():
            old = json.loads(self.store.read(file))
            require(old.get("digest") == digest and old.get("template") == name, "ID conflict")
            require(old.get("job_id"), "Uncertain previous submission. Reconcile with Slurm")
            return old
        argv = self.ssh_args()
        record = dict(template=name, digest=digest, submitted_at=int(time.time()))
        self.store.create(file, json.dumps(record).encode())
        try:
            output = self.run([*argv, "sbatch --parsable --job-name=cvg-" + name +
                               " --output=cvg-%j.out --error=cvg-%j.out"], timeout=35, stdin=script)
            require(re.fullmatch(r"[1-9][0-9]{0,17}(;[A-Za-z0-9_.-]+)?", output),
                    "Unexpected job identifier")
        except Refused:
            raise Refused("Submission outcome uncertain. Inspect the queue before any retry") from None
        record["job_id"] = output.split(";")[0]
        self.store.save(file, record)
        return record

    def _owned(self, job_id):
        require(re.fullmatch("[1-9][0-9]{0,17}", job_id), "Invalid job ID")
        require(any(json.loads(self.store.read(p.name)).get("job_id") == job_id
                    for p in self.store.root.glob("request-*.json")), "Unknown local submission")

    def progress(self, job_id):
        self._owned(job_id)
        output = self._remote(f"sacct -X -n -P -j {job_id} --format=JobID,State,Elapsed")
        return {"job_id": job_id, "records": self._rows(output, ("id", "state", "elapsed"))}

    def results(self, job_id):
        self._owned(job_id)
        path = "cvg-" + job_id + ".json"
        raw = self._remote(f"test -f {path} && test ! -L {path} && "
                           f'test "$(wc -c < {path})" -le 65536 && head -c 65536 -- {path}')
        try:
            return {"job_id": job_id, "result": json.loads(raw)}
        except (ValueError, RecursionError):
            raise Refused("Invalid job result JSON") from None

    def log(self, job_id):
        self._owned(job_id)
        path = "cvg-" + job_id + ".out"
        output = self._remote(f"test -f {path} && test ! -L {path} && tail -c 16384 -- {path}")
        return {"job_id": job_id, "tail": output}
