#!/bin/bash
# Copy the results folder from donald into server_results/ (git-ignored).
# Run it on your laptop, in WSL (it needs ssh and rsync):
#
#   bash testbed/pull_results.sh [--no-pcap] <student-linux password> <lichking password> [<donald password>]
#
#   - The donald password defaults to the lichking password.
#   - Without passwords, the script asks for them (they then do not end up in your shell history).
#   - --no-pcap skips the packet captures, which take up most of the space.
#
# The first run asks for your usernames and remembers them in testbed/.server_login (git-ignored).
# Passwords are never written to disk. Only new or changed files are copied, so run it again if the
# connection drops. Nothing is deleted, neither on donald nor in server_results/.
set -euo pipefail

JUMP_HOST=student-linux.tudelft.nl
LICHKING_HOST=131.180.178.55
DONALD_HOST=10.10.2.22
REMOTE_RESULTS=razvan/results          # on donald, relative to your home folder

here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
target=$(dirname "$here")/server_results
login_file=$here/.server_login

usage() {
    sed -n '2,13p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//' >&2
    exit 2
}

# ---------------------------------------------------------------- arguments

rsync_options=()
while [ $# -gt 0 ]; do
    case "$1" in
    --no-pcap) rsync_options+=(--exclude '*.pcap'); shift ;;
    -h | --help) usage ;;
    --) shift; break ;;                # everything after -- is a password, also if it starts with -
    --*) echo "Unknown option $1 (write -- before a password that starts with --)" >&2; exit 2 ;;
    *) break ;;
    esac
done
[ $# -eq 0 ] || [ $# -eq 2 ] || [ $# -eq 3 ] || usage

for tool in ssh rsync; do
    command -v "$tool" > /dev/null || { echo "$tool is not installed here. Run this script in WSL." >&2; exit 1; }
done

if [ $# -gt 0 ]; then
    PULL_PW_JUMP=$1
    PULL_PW_LICHKING=$2
    PULL_PW_DONALD=${3:-$2}
else
    read -rsp "Password on $JUMP_HOST: " PULL_PW_JUMP; echo
    read -rsp "Password on lichking: " PULL_PW_LICHKING; echo
    read -rsp "Password on donald (Enter = same as lichking): " PULL_PW_DONALD; echo
    PULL_PW_DONALD=${PULL_PW_DONALD:-$PULL_PW_LICHKING}
fi
export PULL_PW_JUMP PULL_PW_LICHKING PULL_PW_DONALD JUMP_HOST LICHKING_HOST DONALD_HOST

# ---------------------------------------------------------------- usernames

if [ ! -f "$login_file" ]; then
    read -rp "Your username on $JUMP_HOST (NetID): " netid
    read -rp "Your username on lichking: " lichking_user
    read -rp "Your username on donald (Enter = $lichking_user): " donald_user
    printf '%s\n' "$netid" "$lichking_user" "${donald_user:-$lichking_user}" > "$login_file"
    echo "Saved in $login_file. Delete that file to change them."
fi
{ read -r netid; read -r lichking_user; read -r donald_user; } < <(tr -d '\r' < "$login_file") || true
for name in "$netid" "$lichking_user" "$donald_user"; do
    [[ $name =~ ^[A-Za-z0-9._-]+$ ]] || { echo "Invalid username '$name': delete $login_file and try again" >&2; exit 1; }
done

# ---------------------------------------------------------------- connection

tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT

cat > "$tmp/ssh_config" << EOF
Host *
    StrictHostKeyChecking accept-new
    NumberOfPasswordPrompts 1
    ConnectTimeout 20
    ServerAliveInterval 15
    ServerAliveCountMax 4
Host tud-jump
    HostName $JUMP_HOST
    User $netid
Host lichking
    HostName $LICHKING_HOST
    User $lichking_user
    ProxyJump tud-jump
Host donald
    HostName $DONALD_HOST
    User $donald_user
    ProxyJump lichking
EOF

# ssh runs this instead of asking on the terminal. Its question names the host, which says
# which password to give. The passwords themselves are only in the environment.
cat > "$tmp/askpass" << 'EOF'
#!/bin/sh
case "$1" in
*"@$JUMP_HOST"*) printf '%s\n' "$PULL_PW_JUMP" ;;
*"@$LICHKING_HOST"*) printf '%s\n' "$PULL_PW_LICHKING" ;;
*"@$DONALD_HOST"*) printf '%s\n' "$PULL_PW_DONALD" ;;
*) exit 1 ;;
esac
EOF
chmod 700 "$tmp/askpass"
export SSH_ASKPASS="$tmp/askpass" SSH_ASKPASS_REQUIRE=force

# ---------------------------------------------------------------- copy

mkdir -p "$target"
echo "Copying donald:$REMOTE_RESULTS to $target"
if rsync -rtz --partial --info=name1,stats1 ${rsync_options[@]+"${rsync_options[@]}"} \
    -e "ssh -F $tmp/ssh_config" "donald:$REMOTE_RESULTS/" "$target/"; then
    echo "Done. Campaigns in $target:"
    find "$target" -mindepth 1 -maxdepth 1 -type d -printf '  %f\n' | sort
else
    code=$?
    echo "The copy failed (rsync exit code $code)." >&2
    echo "'Permission denied' above: a wrong password or username (the message names the host)." >&2
    echo "Timeout: is eduVPN on? Connection lost halfway: run the same command again, it continues." >&2
    exit "$code"
fi
