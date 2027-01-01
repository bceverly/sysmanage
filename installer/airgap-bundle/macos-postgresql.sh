#!/bin/sh
# Copyright (c) 2024-2027 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.
#
# macos-postgresql.sh -- PostgreSQL for the SysManage server on an air-gapped
# Mac, from the air-gap media (ROADMAP 28.35, 2026-12-27).  The media's
# macos/install.sh runs it as root:
#
#   macos-postgresql.sh install      before the server's .pkg
#   macos-postgresql.sh configure    after it (writes the database password)
#
# install, on a Mac with no PostgreSQL (no postgres program in the usual
# places, nothing listening on port 5432, no /Library/PostgreSQL/<major>):
#   * holds EnterpriseDB's macOS binaries zip on the media to the SHA-256 and
#     SHA-512 pinned below (scripts/buildAirGapBundle.sh reads the same three
#     lines and checks the download, and every program's Developer ID
#     signature, when it builds the media);
#   * unpacks bin, lib and share to /Library/PostgreSQL/<major> and checks
#     every program and library with codesign (valid, team 26QKX55P9K,
#     EnterpriseDB Corporation) before running any of them;
#   * initializes /Library/PostgreSQL/<major>/data as the system's _postgres
#     account (UTF-8, built-in C.UTF-8 locale, scram-sha-256, localhost
#     only) and starts it from launchd (com.sysmanage.postgresql);
#   * creates the sysmanage role and database with a generated password,
#     kept root-only in /Library/PostgreSQL/<major>/sysmanage-password.txt
#     with the postgres superuser's.
# configure puts that password into registry.password of /etc/sysmanage.yaml
# (or, before it exists, of the /etc/sysmanage.yaml.example the .pkg wrote),
# replacing only the example's CHANGE_ME placeholder.

set -eu

# The PostgreSQL the media carry (EnterpriseDB's macOS binaries zip,
# universal arm64 + x86_64).  scripts/buildAirGapBundle.sh reads these lines:
# keep the form NAME="value".
PG_ZIP_NAME="postgresql-18.7-1-osx-binaries.zip"
PG_ZIP_SHA256="402d1542735f2ad562517a30d73a6c3cc5ebbdf46530ecf7a5cdb5cac27f2da4"
PG_ZIP_SHA512="e9d7c4b105f15cc347e16f0a2c6d8dc0167c795948598da08edb648c2d2870e37eec3f2d647dbb5a3dcf98d7d6f1fdbcfc47ccfe05ed5d3740276727f12fb2eb"
PG_MAJOR="18"
PG_TEAM="26QKX55P9K"

MEDIA=$(cd "$(dirname "$0")" && pwd)
PG_HOME="${PG_HOME:-/Library/PostgreSQL/$PG_MAJOR}"
PG_DATA="$PG_HOME/data"
PG_SECRETS="$PG_HOME/sysmanage-password.txt"
PLIST=/Library/LaunchDaemons/com.sysmanage.postgresql.plist
PG_USER=_postgres
CONFIG="${SYSMANAGE_CONFIG:-/etc/sysmanage.yaml}"

say() { echo "[air-gap postgresql] $*"; }
die() { echo "[air-gap postgresql] ERROR: $*" >&2; exit 1; }

# Why PostgreSQL must not be installed here; empty: install it.
presence() {
	for p in /Library/PostgreSQL/*/bin/postgres /opt/homebrew/bin/postgres \
		/opt/homebrew/opt/postgresql*/bin/postgres /usr/local/bin/postgres \
		/usr/local/opt/postgresql*/bin/postgres \
		/Applications/Postgres.app/Contents/Versions/*/bin/postgres; do
		[ -x "$p" ] && { echo "PostgreSQL is already installed ($p)"; return; }
	done
	if lsof -nP -iTCP:5432 -sTCP:LISTEN >/dev/null 2>&1; then
		echo "something already listens on port 5432"
		return
	fi
	[ -e "$PG_HOME" ] && echo "$PG_HOME already exists"
	return 0
}

digest_ok() {
	[ "$(shasum -a 256 "$1" | awk '{print $1}')" = "$PG_ZIP_SHA256" ] &&
		[ "$(shasum -a 512 "$1" | awk '{print $1}')" = "$PG_ZIP_SHA512" ]
}

# Every Mach-O program and library under $1: a valid signature by the team.
check_signatures() {
	n=0
	list=$(mktemp /var/tmp/sysmanage-pgfiles.XXXXXX)
	find "$1/bin" "$1/lib" -type f ! -name '*.a' > "$list"
	while IFS= read -r f; do
		file -b "$f" | grep -q Mach-O || continue
		codesign --verify --strict "$f" 2>/dev/null || die "$f: its code signature does not verify; PostgreSQL not installed"
		codesign -dvv "$f" 2>&1 | grep -q "^TeamIdentifier=$PG_TEAM\$" || die "$f: not signed by EnterpriseDB Corporation ($PG_TEAM); PostgreSQL not installed"
		n=$((n + 1))
	done < "$list"
	rm -f "$list"
	[ "$n" -gt 0 ] || die "no PostgreSQL programs under $1"
	say "Checked the EnterpriseDB code signatures of $n programs and libraries."
}

random_password() {
	openssl rand -base64 33 | tr -d '/+=\n' | cut -c1-32
}

as_postgres() {
	sudo -u "$PG_USER" "$@"
}

write_plist() {
	cat > "$PLIST" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
	<key>Label</key><string>com.sysmanage.postgresql</string>
	<key>UserName</key><string>$PG_USER</string>
	<key>ProgramArguments</key>
	<array>
		<string>$PG_HOME/bin/postgres</string>
		<string>-D</string>
		<string>$PG_DATA</string>
	</array>
	<key>RunAtLoad</key><true/>
	<key>KeepAlive</key><true/>
	<key>StandardErrorPath</key><string>$PG_HOME/postgresql.log</string>
</dict>
</plist>
EOF
	chown root:wheel "$PLIST"
	chmod 644 "$PLIST"
}

unpack() {
	work=$(mktemp -d /var/tmp/sysmanage-pg.XXXXXX)
	# Only what the server runs: bin, lib and share (not pgAdmin, StackBuilder,
	# the documentation or the headers).
	unzip -q "$MEDIA/$PG_ZIP_NAME" 'pgsql/bin/*' 'pgsql/lib/*' 'pgsql/share/*' -d "$work"
	check_signatures "$work/pgsql"
	mkdir -p "$PG_HOME"
	mv "$work/pgsql/bin" "$work/pgsql/lib" "$work/pgsql/share" "$PG_HOME/"
	rm -rf "$work"
	chown -R root:wheel "$PG_HOME"
}

cmd_install() {
	why=$(presence)
	if [ -n "$why" ]; then
		say "PostgreSQL not installed from the media: $why."
		return 0
	fi
	[ -f "$MEDIA/$PG_ZIP_NAME" ] || { say "WARNING: the media carry no PostgreSQL; install one, then set registry.password in $CONFIG."; return 0; }
	say "Checking $PG_ZIP_NAME against its pinned SHA-256 and SHA-512..."
	digest_ok "$MEDIA/$PG_ZIP_NAME" || die "$PG_ZIP_NAME does not match its pinned SHA-256 and SHA-512; not installing it"
	id "$PG_USER" >/dev/null 2>&1 || die "the system account $PG_USER is missing"
	say "Installing PostgreSQL $PG_MAJOR in $PG_HOME..."
	unpack
	umask 077
	super=$(random_password)
	app=$(random_password)
	printf 'postgres superuser: %s\nsysmanage: %s\n' "$super" "$app" > "$PG_SECRETS"
	chmod 600 "$PG_SECRETS"
	mkdir -p "$PG_DATA"
	chown "$PG_USER" "$PG_DATA"
	chmod 700 "$PG_DATA"
	pwfile=$(mktemp /var/tmp/sysmanage-pgpw.XXXXXX)
	printf '%s\n' "$super" > "$pwfile"
	chown "$PG_USER" "$pwfile"
	as_postgres "$PG_HOME/bin/initdb" -D "$PG_DATA" -U postgres --pwfile="$pwfile" \
		-A scram-sha-256 -E UTF8 --locale-provider=builtin --locale=C.UTF-8 >/dev/null
	rm -f "$pwfile"
	echo "listen_addresses = 'localhost'" >> "$PG_DATA/postgresql.conf"
	write_plist
	launchctl bootstrap system "$PLIST" 2>/dev/null || launchctl load -w "$PLIST"
	i=0
	until PGPASSWORD="$super" "$PG_HOME/bin/pg_isready" -q -h localhost; do
		i=$((i + 1))
		[ "$i" -lt 60 ] || die "PostgreSQL did not start; see $PG_HOME/postgresql.log"
		sleep 1
	done
	# The password goes over stdin, never on a command line.
	printf "CREATE ROLE sysmanage LOGIN PASSWORD '%s';\nCREATE DATABASE sysmanage OWNER sysmanage;\n" "$app" |
		PGPASSWORD="$super" "$PG_HOME/bin/psql" -q -v ON_ERROR_STOP=1 -h localhost -U postgres -d postgres >/dev/null
	say "PostgreSQL $PG_MAJOR runs from launchd (com.sysmanage.postgresql); database sysmanage created."
	say "Its passwords are in $PG_SECRETS (root only)."
}

# registry.password in $1, when it is still the example's placeholder.
set_password() {
	file=$1 password=$2
	awk -v pw="$password" '
		/^[A-Za-z_]+:/ { block = $1 }
		block == "registry:" && !done && /^[ \t]+password:/ {
			value = $0; sub(/^[ \t]+password:[ \t]*/, "", value); gsub(/["'\'']/, "", value)
			if (value != "" && value !~ /^CHANGE_ME/) { print; kept = 1; next }
			indent = $0; sub(/password:.*/, "", indent)
			print indent "password: \"" pw "\"   # generated by the air-gap installer"
			done = 1; next
		}
		{ print }
		END { if (kept) exit 3; if (!done) exit 4 }
	' "$file" > "$file.airgap" && rc=0 || rc=$?
	case "$rc" in
		0) cat "$file.airgap" > "$file"; rm -f "$file.airgap"; say "Wrote the database password to registry.password in $file." ;;
		3) rm -f "$file.airgap"; say "registry.password in $file is already set; left as is." ;;
		*) rm -f "$file.airgap"; say "WARNING: no registry.password line in $file; set it from $PG_SECRETS." ;;
	esac
}

cmd_configure() {
	[ -f "$PG_SECRETS" ] || return 0
	app=$(sed -n 's/^sysmanage: //p' "$PG_SECRETS")
	[ -n "$app" ] || die "$PG_SECRETS has no sysmanage password"
	if [ -f "$CONFIG" ]; then
		set_password "$CONFIG" "$app"
	elif [ -f "$CONFIG.example" ]; then
		set_password "$CONFIG.example" "$app"
		say "Copy $CONFIG.example to $CONFIG when you configure the server; it carries the password."
	else
		say "WARNING: neither $CONFIG nor $CONFIG.example exists; set registry.password from $PG_SECRETS."
	fi
}

case "${1:-}" in
	install) cmd_install ;;
	configure) cmd_configure ;;
	*) echo "usage: $0 install|configure" >&2; exit 2 ;;
esac
