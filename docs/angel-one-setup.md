# Angel One SmartAPI setup (data feed, paper only)

SmartAPI is free. This project uses it for market data only — there is
no order placement code, real orders stay locked.

## 1. Enable TOTP

Go to the SmartAPI portal's Enable TOTP page, enter client ID and PIN,
then the OTP sent to your email/mobile. Save the secret key shown under
the QR code ("Can't scan? Copy the key") — the script needs that key,
not just the QR scan. You can also scan the QR into Google Authenticator.

## 2. Create a SmartAPI app

Log in to the SmartAPI portal, open "My Smart API & Apps", click
"+ ADD APP", fill the fields (a redirect URL is required by the form),
and register the static IP the script will run from. Copy the API key.

Note: API orders are executed only from the registered static IP.
We place no orders, but register the IP anyway so login works cleanly.

## 3. Set environment variables

```bash
export ANGEL_API_KEY=...
export ANGEL_CLIENT_CODE=...
export ANGEL_PIN=...
export ANGEL_TOTP_SECRET=...
```

Never commit these, never paste them in chat or screenshots. The PIN
plus TOTP secret together can sign in to the account.

## 4. Test the feed

```bash
python3 -m feed.angel_one
```

Expected: login OK and live Nifty/Sensex index quotes printed.
Tokens expire at midnight; the script logs in fresh each run.
