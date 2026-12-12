# HTTPS, sign-in and putting Kestrel on the internet

## HTTPS on your network

The installer creates a self-signed certificate (`make_cert.sh`) valid for the
Pi's name and IP addresses, and nginx serves Kestrel on HTTPS (port 443).
Plain HTTP redirects to it. Browsers warn about a self-signed certificate until
you accept it once, or install `/etc/ssl/kestrel/kestrel.crt` on your devices
as trusted.

- **Your own certificate:** put it at `/etc/ssl/kestrel/kestrel.crt` and its key
  at `/etc/ssl/kestrel/kestrel.key`, then `sudo systemctl reload nginx`. Updates
  never replace an existing certificate.
- **New self-signed one** (for example after changing the Pi's IP address):
  `sudo sh make_cert.sh --renew && sudo systemctl reload nginx` from the repo folder.

## Two-step sign-in, or home network only

Two-step sign-in (password plus a 6-digit authenticator code) is on unless you
switch it off. Switched off, Kestrel accepts a password alone, but **only from
private addresses** (your LAN or a VPN): sign-ins and sessions from the internet
are refused. Switch it on or off on the server only:

    sudo -u alpaca /opt/alpaca-paper-bot/venv/bin/python /opt/alpaca-paper-bot/setup_2fa.py         # on
    sudo -u alpaca /opt/alpaca-paper-bot/venv/bin/python /opt/alpaca-paper-bot/setup_2fa.py --off   # off

# Putting Kestrel on the internet

Kestrel can be reached from the internet safely behind a TLS-terminating proxy
such as HAProxy, with two-step sign-in on. Sessions last 12 hours.

## Before you open it up

1. Update to V23.3 or later and set up two-step sign-in **on the server**:

       sudo -u alpaca /opt/alpaca-paper-bot/venv/bin/python /opt/alpaca-paper-bot/setup_2fa.py

   Scan the QR code, enter a code to confirm, and save the 8 recovery codes in a
   password manager. Nobody can sign in until this is done.
2. Use a long, unique password. To change it (this signs every device out):

       sudo -u alpaca /opt/alpaca-paper-bot/venv/bin/python /opt/alpaca-paper-bot/set_dashboard_password.py

3. Sign in once on the LAN (`http://<pi-address>/alpaca/`) to check it works.

## HAProxy

Point HAProxy at the Pi's nginx on port 443, so the traffic stays encrypted on
your LAN too. The parts that matter: HTTPS only, tell Kestrel the visitor used
HTTPS, pass the visitor's address on, and slow down anyone hammering the site.

    frontend http_in
        bind :80
        http-request redirect scheme https code 301

    frontend https_in
        bind :443 ssl crt /etc/haproxy/certs/kestrel.example.com.pem alpn h2,http/1.1
        http-request set-header X-Forwarded-Proto https
        option forwardfor
        # at most 30 requests per 10 seconds per address
        stick-table type ip size 100k expire 15m store http_req_rate(10s)
        http-request track-sc0 src
        http-request deny deny_status 429 if { sc_http_req_rate(0) gt 30 }
        use_backend kestrel if { req.hdr(host) -i kestrel.example.com }

    backend kestrel
        http-response set-header X-Robots-Tag "noindex, nofollow"
        # the Pi's self-signed certificate: trust it by copying it to HAProxy,
        # or use "verify none" if HAProxy and the Pi share a trusted LAN
        server pi 192.168.50.5:443 ssl verify required ca-file /etc/haproxy/kestrel-pi.crt check

Kestrel reads `X-Forwarded-Proto` (to mark its cookie Secure and send HSTS) and
`X-Forwarded-For` (to log and rate-limit the real visitor). It works out the
visitor from the right of `X-Forwarded-For`, skipping private addresses such as
HAProxy's, so a visitor can't hide behind a forged header.

## What protects the sign-in

- Password, then an authenticator code; each code works once. Recovery codes
  work once each.
- 5 wrong attempts lock sign-in for 15 minutes. 20 failures from one address
  in 15 minutes block that address.
- Every sign-in, failure, lock and sign-out is in the service events log
  (Settings, System).
- The session cookie is HttpOnly, SameSite=Lax and, over HTTPS, Secure. It
  ends 12 hours after sign-in. Changing the password or 2FA signs every device out.
- Every change the dashboard makes must carry its own request header and come
  from the dashboard's own origin, so another website can't make your browser
  change settings, replace keys or restart the bot.
- Security headers on every page: Content-Security-Policy, X-Frame-Options,
  X-Content-Type-Options, Referrer-Policy, and HSTS over HTTPS.

## Lost your phone?

Sign in with a recovery code, then run `setup_2fa.py` again on the server to
add the new phone (this replaces the old one and issues new recovery codes).
For new recovery codes only: `setup_2fa.py --new-recovery-codes`.
