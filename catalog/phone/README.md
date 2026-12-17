# phone

A lasting debugging link to the operator's Android phone over a private Tailscale network (D116).

| Part | What it does |
|---|---|
| Container `steward-phone` | Tailscale and Google's adb, both pinned and checked. It has its own network, publishes no port and refuses incoming connections, so only it can reach the phone and the phone cannot reach the server. |
| `steward-phone-watch.service` | Every 20 seconds it asks whether the phone is still connected, and reconnects when it is not. It never wakes a connected phone for this more than once in 5 minutes. |
| `steward phone signin / pair` | Join the Tailscale network; pair with the six-digit code on the phone (the pairing port is found by itself). |
| `steward phone status / connect / info` | Where the link stands and what to do next; try now; battery, storage, Android version. |
| `steward phone pause / resume` | Disconnect and stay off; start again. |
| `guards/raw-phone.py` | Stops agents from going around these commands into the container. |
| Check `phone-link` | The link runs, is signed in, and waits for nothing from the operator. |

## What reconnects by itself

| Event | What happens |
|---|---|
| Wi-Fi or mobile data changes, the phone sleeps, the server restarts | Reconnects. |
| The phone restarts | Android switches debugging off and closes the fixed port. The operator unlocks the phone and, on Wi-Fi, switches Wireless debugging on once. The link finds its new random port and sets the fixed port again. |
| The phone forgets the server (revoked, factory reset) | Pair again; Android wants the code from its screen. |

## Settings

`config/phone.json`, all optional: `{"device": "my-phone", "fixed_port": 5555, "cpus": 0.5, "memory_mib": 384}`.
With `"fixed_port": null` only Android's encrypted wireless debugging is used, which works on Wi-Fi alone. The fixed port
is open on every network the phone joins; it accepts only approved keys, and between server and phone Tailscale encrypts it.

Xiaomi, Redmi and POCO: also switch on "USB debugging (Security settings)" and "Install via USB" in Developer options, and
let Tailscale start by itself and run without battery limits.
