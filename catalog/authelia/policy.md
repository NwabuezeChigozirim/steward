## Login gate (Authelia)
- Private apps sit behind the gate middleware `steward-gate`: the owner's password and a TOTP code or passkey.
  Anything the gate does not name is denied.
- The owner's password is the operator's: only the operator runs `steward gate passwd` and `steward gate code`,
  in their own terminal. Never ask for the password, and never read the gate's notification file.
- Opening a host without the gate is a break-glass: `steward gate open <host> --for 30m --operator-approved "..."`.
