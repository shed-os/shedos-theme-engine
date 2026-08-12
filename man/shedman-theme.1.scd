shedman-theme(1)

# NAME

shedman-theme - inspect and switch the system theme

# SYNOPSIS

*shedman theme* {*list*|*get*}++
*shedman theme* *set* _key_ _value_++
*shedman theme* *apply*

# DESCRIPTION

Manages the *[theme]* section of */etc/shedos/system.toml* and
re-renders */etc/shedos/themes/current/* — the outputs every themed
surface reads (hyprland borders, waybar, walker, kitty, mako, fzf,
the greeter, lock and power overlays, GTK). After *set*/*apply*,
running surfaces reload live via the post-apply hooks.

# COMMANDS

*list*
	Every palette on the search path, listed once.

*get*
	Current *[theme]* values.

*set* _key_ _value_
	Set *palette*, *wallpaper* (absolute path), *font_ui*, or
	*font_mono*; re-renders automatically.

*apply*
	Re-render without changing values.

# PALETTES

Palettes are looked for in */etc/shedos/themes/palettes/* first and
*/usr/share/shedos/themes/palettes/* second. A theme package owns its
palettes under */usr/share*, where pacman keeps them across upgrades;
a file dropped in */etc* overrides the one of the same name.

A palette is a TOML file whose *[colors]* table defines all 26 tokens —
_base_, _mantle_, _crust_, _text_, _subtext0_, _subtext1_, _surface0_,
_surface1_, _surface2_, _overlay0_, _overlay1_, _overlay2_, _blue_,
_lavender_, _sapphire_, _sky_, _teal_, _green_, _yellow_, _peach_,
_maroon_, _red_, _mauve_, _pink_, _flamingo_ and _rosewater_ — each as
*#rrggbb*, and whose *[accent]* table names a _primary_ and a
_secondary_ among them. A palette missing a token is refused by name
before anything is written, so the live theme survives a bad one.

A theme package may name the GTK theme its palettes were drawn against
in a TOML file under */usr/share/shedos/themes/metadata/*:

```
[palettes.catppuccin-mocha-blue]
gtk-theme = "catppuccin-mocha-blue-standard+default"
```

Files in */etc/shedos/themes/metadata/* are read first. When nothing
names one, the theme name is derived from the accent, which is what
every palette got before there was anywhere to say otherwise.

# POST-APPLY HOOKS

Every executable *\*.sh* in */etc/shedos/themes/post-apply.d/* runs
after a successful render, in the session of the user who invoked the
command rather than as root, because the daemons they talk to — the
wallpaper daemon, waybar, walker — live under that user. A hook that
exits non-zero is reported and the apply still succeeds. When the
directory holds no hook the render is reported as done with nothing
asked to reload, rather than passing in silence.

# SEE ALSO

*shedman*(1), *shedman-apply*(1)
