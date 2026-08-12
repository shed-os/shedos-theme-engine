# shedos-theme-engine

The theme reconciler. It reads `[theme]` out of `/etc/shedos/system.toml`, finds
the palette it names, and renders ten files into `/etc/shedos/themes/current/` —
the palette in four dialects, the terminal and notification colours, the fzf
options for both shells, the prompt, the greeter's values and a `gsettings`
script — plus the wallpaper pair and a sentinel. `shedman theme` is the verb
that drives it and ships from here with it.

The outputs are an ABI. `SCHEMA_VERSION` is stamped into every one of them, and
the directory is replaced by renaming `current.tmp` onto `current` rather than
written into, because five Rust surfaces watch the parent directory for that
rename instead of polling. `test/theme-render` pins both.

Palettes are looked for in `/etc/shedos/themes/palettes/` and then
`/usr/share/shedos/themes/palettes/`. A theme package owns the second; a file
dropped in the first overrides one of the same name. A palette has to define
all 26 colour tokens and name an accent among them, and one that does not is
refused by name before anything is written, so a bad palette cannot take the
live theme down with it. `CANONICAL_PALETTE` in the renderer is where those
tokens and the colours ShedOS means by them are written down once.

Hooks go in `/etc/shedos/themes/post-apply.d/`, which this package owns and
ships whether or not anything has dropped a hook in it. They run after a
successful render, in the invoking user's session rather than as root, and a
render that finds none says so instead of passing in silence.
