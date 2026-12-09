# Pairing by QR code

Typing a 20-character pairing code on a phone is error-prone, so the desktop app
(`desktop/`, *OpenMacwin → Pair a phone*) shows it as a QR code and the Android
app scans it (**Scan QR code** on the Home screen). One scan sets everything
the phone needs on your local Wi-Fi: the shared pairing code and approval of
this computer's daemon. The code can also be typed manually under **Pairing code**.

## What the QR code holds

```text
mwspair://pair?c=<pairing code>&i=<computer device id>&n=<computer name>
```

All values are URL-encoded and read from the daemon's `~/.macwinshare/config.json`
(`secret`, `device_id`, `device_name`), so `i` is the daemon's own device id.
The same link is displayed under the QR code and can be copied and pasted into
the phone instead.

## What the phone does with it

1. Saves `c` as its pairing code and re-keys its local encryption engine.
2. Adds `i` to its approved devices so the computer needs no separate approval.
3. Restarts sharing. Within a few seconds the computer connects directly over
   your local Wi-Fi / LAN.

## Security

The QR code carries the group's shared pairing code, so treat it as sensitive:
anyone who photographs it on the same Wi-Fi can join your local group. The
desktop app reveals the QR only after clicking **Show QR code** and hides it
automatically after two minutes. Rotating the pairing code on any device and
re-pairing immediately cuts off every device that does not receive the new code.
