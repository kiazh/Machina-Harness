#!/usr/bin/env bash
# Resolve (and, when needed, create) the stable identity used to sign the
# Machina Notch bundle. A stable certificate keeps the designated requirement
# identical across rebuilds so macOS keeps the permissions the user granted.
#
# Usage:
#   signing.sh [ensure|resolve]
#
# "ensure" creates the local identity when none is usable. "resolve" only
# reports an existing identity and fails instead of creating one.
set -euo pipefail

MODE="${1:-ensure}"
CN="${MACHINA_NOTCH_SIGN_CN:-Machina Notch Local Signing}"
SIGNING_DIR="${MACHINA_NOTCH_SIGNING_DIR:-${HOME}/.machina/signing}"
KEYCHAIN="${SIGNING_DIR}/machina-notch-signing.keychain-db"
PASSWORD_FILE="${SIGNING_DIR}/keychain-password"
KEY_FILE="${SIGNING_DIR}/identity.key"
CERT_FILE="${SIGNING_DIR}/identity.crt"
OPENSSL_CONFIG="${SIGNING_DIR}/openssl.cnf"
SECURITY="${MACHINA_NOTCH_SECURITY_BIN:-/usr/bin/security}"
OPENSSL="${MACHINA_NOTCH_OPENSSL_BIN:-/usr/bin/openssl}"

log() {
    printf 'Machina Notch signing: %s\n' "$*" >&2
}

die() {
    printf 'Machina Notch signing: %s\n' "$1" >&2
    shift
    for line in "$@"; do
        printf '%s\n' "$line" >&2
    done
    exit 1
}

require_tools() {
    [[ -x "$SECURITY" ]] || die "The macOS security tool was not found at $SECURITY."
    [[ -x "$OPENSSL" ]] || die "OpenSSL was not found at $OPENSSL."
}

apple_identities() {
    unlock_keychain
    "$SECURITY" find-identity -v -p codesigning 2>/dev/null | awk '
        /"[^"]*"/ {
            if ($0 ~ /"Apple Development: / || $0 ~ /"Developer ID Application: /) {
                if (length($2) == 40 && $2 ~ /^[0-9A-Fa-f]+$/) print $2
            }
        }' || true
}

identity_is_known() {
    local identity="$1" upper
    unlock_keychain
    if "$SECURITY" find-identity -v -p codesigning 2>/dev/null | grep -Fq -- "$identity"; then
        return 0
    fi
    if [[ "$identity" =~ ^[0-9A-Fa-f]{40}$ ]]; then
        upper="$(printf '%s' "$identity" | tr '[:lower:]' '[:upper:]')"
        if "$SECURITY" find-certificate -a -Z 2>/dev/null | grep -Fq -- "$upper"; then
            return 0
        fi
    else
        if "$SECURITY" find-certificate -c "$identity" >/dev/null 2>&1; then
            return 0
        fi
    fi
    return 1
}

local_identity() {
    local hash=""
    unlock_keychain
    [[ -f "$KEYCHAIN" ]] || return 0
    hash="$("$SECURITY" find-identity -v -p codesigning "$KEYCHAIN" 2>/dev/null |
        awk -v cn="\"${CN}\"" 'index($0, cn) { print $2; exit }' || true)"
    if [[ -z "$hash" ]]; then
        # find-identity only lists certificates trusted by Apple's policy.
        # codesign also accepts a self-signed certificate by its SHA-1 hash.
        hash="$("$SECURITY" find-certificate -a -c "$CN" -Z "$KEYCHAIN" 2>/dev/null |
            awk '/SHA-1 hash:/ { print $3; exit }' || true)"
    fi
    printf '%s' "$hash"
}

add_to_search_list() {
    local entry found=0
    local current=()
    [[ -f "$KEYCHAIN" ]] || return 0
    while IFS= read -r entry; do
        entry="$(printf '%s' "$entry" |
            sed -e 's/^[[:space:]]*//' -e 's/[[:space:]]*$//' -e 's/^"//' -e 's/"$//')"
        [[ -n "$entry" ]] && current+=("$entry")
        [[ "$entry" == "$KEYCHAIN" ]] && found=1
    done < <("$SECURITY" list-keychains -d user 2>/dev/null || true)
    if [[ "$found" -eq 0 ]]; then
        if [[ "${#current[@]}" -gt 0 ]]; then
            "$SECURITY" list-keychains -d user -s "$KEYCHAIN" "${current[@]}" >/dev/null ||
                die "Machina Notch could not add its signing keychain to the login search list."
        else
            "$SECURITY" list-keychains -d user -s "$KEYCHAIN" >/dev/null ||
                die "Machina Notch could not add its signing keychain to the login search list."
        fi
    fi
}

unlock_keychain() {
    local password
    # No keychain means no lookup and nothing to unlock (first run or an
    # Apple identity selected from the login keychain).
    [[ -f "$KEYCHAIN" ]] || return 0
    [[ -s "$PASSWORD_FILE" ]] ||
        die "The local signing keychain is locked and its password file is missing:" \
            "$PASSWORD_FILE" \
            "Do not enter your login password. Move $SIGNING_DIR aside and run Setup again."
    password="$(cat "$PASSWORD_FILE")"
    # -p supplies the dedicated keychain password. stdin is closed so a broken
    # keychain state fails closed instead of waiting for an interactive prompt.
    "$SECURITY" unlock-keychain -p "$password" "$KEYCHAIN" </dev/null >/dev/null 2>&1 ||
        die "Machina Notch could not unlock its local signing keychain." \
            "Do not enter your login password. Move $SIGNING_DIR aside and run Setup again."
}

write_openssl_config() {
    umask 077
    cat > "$OPENSSL_CONFIG" <<EOF
[ req ]
distinguished_name = dn
x509_extensions = codesign
prompt = no
[ dn ]
CN = ${CN}
O = Machina
C = US
[ codesign ]
basicConstraints = critical,CA:FALSE
keyUsage = critical,digitalSignature
extendedKeyUsage = critical,codeSigning
subjectKeyIdentifier = hash
authorityKeyIdentifier = keyid,issuer
EOF
}

create_identity() {
    local password p12_password p12 identity
    log "creating a stable local code-signing identity ($CN)"
    umask 077
    mkdir -p "$SIGNING_DIR"
    chmod 700 "$SIGNING_DIR"

    if [[ ! -s "$PASSWORD_FILE" ]]; then
        "$OPENSSL" rand -hex 32 > "$PASSWORD_FILE" ||
            die "Machina Notch could not create its signing keychain password."
        chmod 600 "$PASSWORD_FILE"
    fi
    password="$(cat "$PASSWORD_FILE")"

    if [[ -e "$KEY_FILE" && ! -e "$CERT_FILE" ]] || [[ ! -e "$KEY_FILE" && -e "$CERT_FILE" ]]; then
        die "The local signing identity is incomplete in $SIGNING_DIR." \
            "Move $SIGNING_DIR aside and run Setup again to create a new identity."
    fi

    if [[ ! -e "$KEY_FILE" ]]; then
        write_openssl_config
        "$OPENSSL" req -x509 -newkey rsa:2048 -sha256 -days 3650 -nodes \
            -keyout "$KEY_FILE" -out "$CERT_FILE" -config "$OPENSSL_CONFIG" >/dev/null 2>&1 ||
            die "Machina Notch could not create its local signing certificate." \
                "Install Apple's Command Line Tools and run Setup again."
        chmod 600 "$KEY_FILE"
        chmod 644 "$CERT_FILE"
    fi

    if [[ ! -f "$KEYCHAIN" ]]; then
        "$SECURITY" create-keychain -p "$password" "$KEYCHAIN" >/dev/null ||
            die "Machina Notch could not create its local signing keychain."
    fi
    # Do not call set-keychain-settings here. On some macOS versions it asks
    # for interactive authorization even for our own keychain. Unlocking with
    # the stored password immediately before every lookup is enough.
    unlock_keychain

    if ! "$SECURITY" find-certificate -c "$CN" "$KEYCHAIN" >/dev/null 2>&1; then
        p12_password="$("$OPENSSL" rand -hex 32)" ||
            die "Machina Notch could not prepare its local signing identity."
        p12="${SIGNING_DIR}/.identity-$$.p12"
        "$OPENSSL" pkcs12 -export -inkey "$KEY_FILE" -in "$CERT_FILE" -name "$CN" \
            -out "$p12" -passout "pass:${p12_password}" >/dev/null 2>&1 ||
            die "Machina Notch could not package its local signing identity."
        "$SECURITY" import "$p12" -k "$KEYCHAIN" -P "$p12_password" \
            -T /usr/bin/codesign -T /usr/bin/security </dev/null >/dev/null 2>&1 ||
            {
                rm -f "$p12"
                die "macOS could not import the local signing identity." \
                    "Allow Keychain Access when macOS asks, then run Setup again."
            }
        rm -f "$p12"
        "$SECURITY" set-key-partition-list -S apple-tool:,apple:,codesign: -s \
            -k "$password" "$KEYCHAIN" </dev/null >/dev/null 2>&1 || true
    fi

    # Do not add a trust setting. It can wait on a one-time authorization
    # dialog and is unnecessary: codesign accepts the certificate and the
    # designated requirement is certificate-based without it.

    add_to_search_list
    unlock_keychain
    identity="$(local_identity)"
    [[ -n "$identity" ]] ||
        die "The local signing identity was created but macOS does not recognise it." \
            "Open Keychain Access, allow codesign to use \"$CN\", and run Setup again."
    printf '%s\n' "$identity"
}

resolve_identity() {
    local explicit="${MACHINA_NOTCH_SIGN_IDENTITY:-}" apples identity
    if [[ -n "$explicit" ]]; then
        identity_is_known "$explicit" ||
            die "MACHINA_NOTCH_SIGN_IDENTITY=$explicit is not a usable code-signing identity."
        printf '%s\n' "$explicit"
        return 0
    fi

    # Reuse the local identity first. It is the one that keeps the existing
    # macOS grant stable even if a developer identity appears later.
    identity="$(local_identity)"
    if [[ -n "$identity" ]]; then
        printf '%s\n' "$identity"
        return 0
    fi

    apples="$(apple_identities)"
    if [[ "$(printf '%s\n' "$apples" | grep -c . || true)" -eq 1 ]]; then
        printf '%s\n' "$apples"
        return 0
    fi
    return 1
}

main() {
    require_tools
    case "$MODE" in
        unlock)
            unlock_keychain
            ;;
        ensure)
            unlock_keychain
            if identity="$(resolve_identity)"; then
                add_to_search_list
                unlock_keychain
                printf '%s\n' "$identity"
                return 0
            fi
            create_identity
            ;;
        resolve)
            unlock_keychain
            if identity="$(resolve_identity)"; then
                printf '%s\n' "$identity"
                return 0
            fi
            die "No stable Machina Notch signing identity is available." \
                "Run Setup once to create \"$CN\"."
            ;;
        *)
            die "Unknown mode: $MODE" \
                "Use \"signing.sh ensure\", \"signing.sh resolve\" or \"signing.sh unlock\"."
            ;;
    esac
}

main
