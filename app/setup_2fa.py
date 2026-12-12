"""
Set up (or reset) two-step sign-in for the Kestrel dashboard.

Run on the server, as the service user, so it writes to the database the
dashboard reads:

    sudo -u alpaca /opt/alpaca-paper-bot/venv/bin/python /opt/alpaca-paper-bot/setup_2fa.py

It shows a QR code to scan with an authenticator app (Microsoft Authenticator,
Google Authenticator, 1Password, Bitwarden...), asks for a code to prove it
works, then prints 8 one-time recovery codes. Running it again replaces the old
authenticator and recovery codes, and signs every device out.

    --new-recovery-codes   keep the authenticator, just issue 8 new recovery codes
    --off                  switch two-step sign-in off: password only, and then ONLY from
                           your home network (private addresses); add --yes to skip the question
"""
import sys

import pyotp
import qrcode

from auth import new_recovery_codes, sign_out_everywhere, two_factor_required
from database import get_credential, initialize, set_credential


def _print_qr(uri):
    qr = qrcode.QRCode(border=2)
    qr.add_data(uri)
    qr.make(fit=True)
    qr.print_ascii(invert=True)  # dark terminal friendly


def _print_recovery(codes):
    print("\nRecovery codes. Each works once, instead of an authenticator code.")
    print("Save them somewhere safe (a password manager); they won't be shown again:\n")
    for i in range(0, len(codes), 2):
        print("    " + "    ".join(codes[i:i + 2]))
    print()


def main():
    initialize()
    username = get_credential("dashboard_username")
    if not username:
        print("ERROR: set the dashboard username and password first (set_dashboard_password.py)", file=sys.stderr)
        sys.exit(1)

    if "--off" in sys.argv:
        if "--yes" not in sys.argv:
            print("Without two-step sign-in, Kestrel only accepts sign-ins from your home network")
            print("(private addresses such as 192.168.x.x, or a VPN). Sign-ins from the internet are refused.")
            if input("Switch two-step sign-in off? [y/N] ").strip().lower() not in ("y", "yes"):
                print("Nothing changed.")
                return
        set_credential("require_2fa", "0")
        for key in ("totp_secret", "totp_last_step", "recovery_codes"):
            set_credential(key, "")
        sign_out_everywhere()
        print("Two-step sign-in is off. Sign-in now needs only the password, and only works from your home network.")
        print("Every device has been signed out. To turn it back on, run this script without --off.")
        return

    if "--new-recovery-codes" in sys.argv:
        if not get_credential("totp_secret"):
            print("ERROR: two-step sign-in isn't set up yet; run this script without options first", file=sys.stderr)
            sys.exit(1)
        _print_recovery(new_recovery_codes())
        return

    if get_credential("totp_secret") and two_factor_required():
        answer = input("Two-step sign-in is already set up. Replace it (your current app entry stops working)? [y/N] ")
        if answer.strip().lower() not in ("y", "yes"):
            print("Nothing changed.")
            return

    secret = pyotp.random_base32()
    uri = pyotp.TOTP(secret).provisioning_uri(name=username, issuer_name="Kestrel")
    print("\nScan this QR code with your authenticator app:\n")
    _print_qr(uri)
    print(f"Can't scan it? Add an entry by hand: account '{username}', key {secret} (time-based, 6 digits).\n")

    for attempt in range(3):
        code = input("Enter the 6-digit code your app now shows: ").strip().replace(" ", "")
        if pyotp.TOTP(secret).verify(code, valid_window=1):
            break
        print("That code doesn't match. Check the phone's clock is set automatically, and try the next code.")
    else:
        print("Nothing changed. Run this again when you're ready.", file=sys.stderr)
        sys.exit(1)

    set_credential("require_2fa", "1")
    set_credential("totp_secret", secret)
    set_credential("totp_last_step", "0")
    codes = new_recovery_codes()
    sign_out_everywhere()
    print("\nTwo-step sign-in is on. Every device has been signed out.")
    _print_recovery(codes)


if __name__ == "__main__":
    main()
