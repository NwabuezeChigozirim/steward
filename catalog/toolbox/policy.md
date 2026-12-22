## Toolbox
- Tools agents use all the time live once, in the shared toolbox image: `steward toolbox list` shows them and the
  commands to run. A toolbox command runs in a container that is removed when it ends.
- Toolbox containers see only the project workspaces and the toolbox home. Put the files a tool needs in a project.
- Add an everyday tool as a toolbox fragment (`toolbox/<name>.dockerfile`, pinned, every download checked with
  sha256sum -c), then `steward toolbox build`. Do not install it on the host or in each project.
- Run a tool without the network with `STEWARD_TOOLBOX_NETWORK=none` or `steward toolbox run --network none`.
- To reach a project's development servers (a browser check), use `steward toolbox run --network project:<slug> -- <command>`: it joins that
  registered, active project's own Compose network for one run, and so can reach its database too. Never make it the default.
