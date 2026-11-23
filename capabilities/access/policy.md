## Access
- SSH, firewall, sudo and authorized-key changes can lock everyone out. Only with the operator's approval, and only
  through `steward ssh apply` and `steward firewall`, which revert automatically if access breaks.
- `steward access inventory` shows who can log in; `steward access logins` shows new login sources.
