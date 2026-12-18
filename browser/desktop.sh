#!/bin/sh
set -eu
umask 077
mkdir -p "$HOME/profile" "$HOME/runtime"
if [ "$1" = client-login ]; then
    for i in $(seq 1 120); do
        if [ -s "$HOME/auth.html" ]; then break; fi
        sleep .25
    done
    test -s "$HOME/auth.html"
    set -- "file://$HOME/auth.html"
fi
export XDG_RUNTIME_DIR="$HOME/runtime"
LC_ALL=C tr -dc 'A-Za-z0-9' </dev/urandom | head -c 8 > "$HOME/code"
tigervncpasswd -f < "$HOME/code" > "$HOME/vnc"
touch "$XAUTHORITY"
xauth add "$DISPLAY" . "$(od -An -N16 -tx1 /dev/urandom | tr -d ' \n')"
Xtigervnc "$DISPLAY" -auth "$XAUTHORITY" -nolisten tcp -rfbport -1 \
    -rfbunixpath "$HOME/display.sock" -rfbunixmode 0600 -SecurityTypes VncAuth \
    -PasswordFile "$HOME/vnc" -geometry 1200x800 -depth 24 -desktop 'Campus browser' \
    -AcceptCutText=0 -SendCutText=0 &
for i in $(seq 1 80); do
    if xdpyinfo >/dev/null 2>&1; then break; fi
    sleep .25
done
xdpyinfo >/dev/null
openbox &
cat > "$HOME/profile/user.js" <<'EOF'
user_pref("intl.locale.requested", "en-US");
user_pref("intl.accept_languages", "en-US, en");
user_pref("browser.shell.checkDefaultBrowser", false);
user_pref("browser.aboutwelcome.enabled", false);
user_pref("browser.startup.homepage_override.mstone", "ignore");
user_pref("datareporting.policy.dataSubmissionEnabled", false);
user_pref("signon.rememberSignons", false);
user_pref("browser.privatebrowsing.autostart", true);
user_pref("network.proxy.type", 0);
EOF
touch "$HOME/ready"
exec timeout --signal=TERM 900 dbus-run-session -- firefox-esr --no-remote --profile "$HOME/profile" "$1"
