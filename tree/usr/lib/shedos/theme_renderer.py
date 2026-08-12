"""ShedOS theme reconciler.

Reads /etc/shedos/system.toml's [theme] section + the named palette TOML,
and renders ten canonical outputs into /etc/shedos/themes/current/:

  palette.lua       Lua table  (dofile'd by ~/.config/hypr/hyprland.lua;
                    drives border + shadow colors)
  palette.conf      Hyprland $vars  (legacy hyprlang form; kept for user
                    configs that still source it)
  palette.css       CSS @define-color  (imported by waybar/walker styles)
  kitty-colors.conf Terminal colors  (included by ~/.config/kitty/kitty.conf)
  mako-colors.conf  Notification colors  (included by ~/.config/mako/config)
  fzf.zsh           FZF_DEFAULT_OPTS export  (sourced by the skel .zshrc)
  fzf.bash          The same colors for bash  (sourced by the skel .bashrc)
  starship.toml     The prompt, structure + theme palette  (both shells
                    read it via STARSHIP_CONFIG)
  greeter.toml      Concrete values for shedos-greeter / prompt-ui Theme
  gsettings.sh      `gsettings set …` script (executed at Hyprland startup)

Plus the wallpaper pair the desktop and the lock surface read:

  wallpaper.png     Symlink → [theme].wallpaper
  wallpaper-blurred.png
                    The same image softened — a symlink when the source
                    ships a -blurred sibling, a generated file otherwise

Plus one sentinel:

  .applied-at     Unix timestamp of the most recent successful swap;
                  inotify watchers (e.g. shedos-prompt-ui) trigger off
                  this file (or off MOVED_TO on `current` from the
                  parent dir) for a single stable signal per apply.

Palettes resolve from /etc/shedos/themes/palettes/ first and
/usr/share/shedos/themes/palettes/ second: a theme data package owns its
palettes under /usr/share, where pacman keeps them, and a file dropped in
/etc overrides the one of the same name. A palette must carry every token
in CANONICAL_PALETTE, and one that does not is refused before anything is
written.

Re-rendered by `shedman theme apply`, by the install scriptlet, or by
invoking this module directly. The output directory is rewritten via a
`current.tmp/ → current/` rename so a half-render never serves — five Rust
surfaces watch the parent directory for that rename rather than polling —
and a validation pass before it refuses to swap when any output is
malformed (caller's `current/` keeps the previous good theme).
"""

import argparse
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

import tomlkit
import tomlkit.exceptions as tomlkit_exc


SCHEMA_VERSION = 1

# The tokens a palette has to carry, and the colours ShedOS means by them.
# This is the canonical copy: the sets compiled into shedos_palette.py,
# shedos-prompt-ui and the skel hyprland.lua are offline-degradation copies of
# it and are checked against it rather than the other way round.
CANONICAL_PALETTE = {
    "base": "#1e1e2e", "mantle": "#181825", "crust": "#11111b",
    "text": "#cdd6f4", "subtext0": "#a6adc8", "subtext1": "#bac2de",
    "surface0": "#313244", "surface1": "#45475a", "surface2": "#585b70",
    "overlay0": "#6c7086", "overlay1": "#7f849c", "overlay2": "#9399b2",
    "blue": "#89b4fa", "lavender": "#b4befe", "sapphire": "#74c7ec",
    "sky": "#89dceb", "teal": "#94e2d5", "green": "#a6e3a1",
    "yellow": "#f9e2af", "peach": "#fab387", "maroon": "#eba0ac",
    "red": "#f38ba8", "mauve": "#cba6f7", "pink": "#f5c2e7",
    "flamingo": "#f2cdcd", "rosewater": "#f5e0dc",
}
REQUIRED_TOKENS = frozenset(CANONICAL_PALETTE)

ETC_ROOT = Path("/etc")
SHARE_ROOT = Path("/usr/share")

DEFAULT_PALETTE = "catppuccin-mocha-blue"
DEFAULT_WALLPAPER = "/usr/share/shedos/wallpapers/lumen.png"
DEFAULT_FONT_UI = "Inter 11"
DEFAULT_FONT_MONO = "JetBrainsMono Nerd Font"

# Strength of the gaussian blur applied to user-set wallpapers that
# lack a shipped -blurred companion. Tuned to match the look of
# dusk-blurred.png and the other shipped variants.
WALLPAPER_BLUR_KERNEL = "0x30"

HEX_COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")


class ThemeRenderError(Exception):
    pass


def palette_dirs(etc_root=ETC_ROOT, share_root=SHARE_ROOT):
    """The palette search path, the directory that wins first."""
    return [Path(etc_root) / "shedos" / "themes" / "palettes",
            Path(share_root) / "shedos" / "themes" / "palettes"]


def available_palettes(etc_root=ETC_ROOT, share_root=SHARE_ROOT):
    """``{name: path}`` across the search path."""
    found = {}
    for directory in palette_dirs(etc_root, share_root):
        for path in sorted(directory.glob("*.toml")):
            found.setdefault(path.stem, path)
    return found


def _metadata_dirs(etc_root, share_root):
    return [Path(etc_root) / "shedos" / "themes" / "metadata",
            Path(share_root) / "shedos" / "themes" / "metadata"]


def gtk_theme_name(palette_name, primary_token, etc_root=ETC_ROOT,
                   share_root=SHARE_ROOT):
    """The GTK theme a palette asks for, or the name derived from its accent.

    A theme package names the theme it was drawn against; the derivation is
    what every palette got before there was anywhere to say otherwise, and an
    unreadable metadata file is passed over rather than failing the render.
    """
    for directory in _metadata_dirs(etc_root, share_root):
        for path in sorted(directory.glob("*.toml")):
            try:
                doc = tomlkit.parse(path.read_text())
            except (OSError, tomlkit_exc.TOMLKitError):
                continue
            entry = (doc.get("palettes") or {}).get(palette_name) or {}
            named = entry.get("gtk-theme")
            if named:
                return str(named)
    return f"catppuccin-mocha-{primary_token}-standard+default"


def _resolve_theme_inputs(system_doc, etc_root, share_root=SHARE_ROOT):
    theme = (system_doc.get("theme") if isinstance(system_doc, dict) else None) or {}
    wallpaper = theme.get("wallpaper", DEFAULT_WALLPAPER)
    palette_name = theme.get("palette", DEFAULT_PALETTE)
    font_ui = theme.get("font_ui", DEFAULT_FONT_UI)
    font_mono = theme.get("font_mono", DEFAULT_FONT_MONO)

    palette_path = available_palettes(etc_root, share_root).get(palette_name)
    if palette_path is None:
        searched = ", ".join(str(d) for d in palette_dirs(etc_root, share_root))
        raise ThemeRenderError(
            f"palette {palette_name!r} not found in {searched}"
        )
    palette = tomlkit.parse(palette_path.read_text())
    colors = {k: str(v) for k, v in dict(palette.get("colors", {})).items()}
    if not colors:
        raise ThemeRenderError(f"palette {palette_name!r} has no [colors] table")
    for name, value in colors.items():
        if not HEX_COLOR_RE.match(value):
            raise ThemeRenderError(
                f"palette {palette_name!r} color {name!r}={value!r} is not #rrggbb"
            )
    missing = sorted(REQUIRED_TOKENS - set(colors))
    if missing:
        raise ThemeRenderError(
            f"palette {palette_name!r} does not define {', '.join(missing)}"
        )
    accent = palette.get("accent", {})
    primary_token = str(accent.get("primary", "blue"))
    secondary_token = str(accent.get("secondary", "mauve"))
    for role, token in (("primary", primary_token),
                        ("secondary", secondary_token)):
        if token not in colors:
            raise ThemeRenderError(
                f"palette {palette_name!r} accent {role} names {token!r}, "
                f"which its [colors] does not define"
            )

    return {
        "wallpaper": wallpaper,
        "palette_name": palette_name,
        "font_ui": font_ui,
        "font_mono": font_mono,
        "colors": colors,
        "primary_token": primary_token,
        "primary_hex": colors[primary_token],
        "secondary_hex": colors[secondary_token],
        "gtk_theme": gtk_theme_name(palette_name, primary_token,
                                    etc_root, share_root),
    }


def _write_palette_conf(tmp, ctx):
    lines = [f"# output_schema_version = {SCHEMA_VERSION}"]
    for name, hex_value in ctx["colors"].items():
        lines.append(f"${name} = rgba({hex_value.lstrip('#')}ff)")
    lines.append(f"$accent = rgba({ctx['primary_hex'].lstrip('#')}ff)")
    lines.append(f"$accent_secondary = rgba({ctx['secondary_hex'].lstrip('#')}ff)")
    (tmp / "palette.conf").write_text("\n".join(lines) + "\n")


def _write_palette_css(tmp, ctx):
    lines = [
        f"/* output_schema_version = {SCHEMA_VERSION} */",
        "/* Auto-generated by shedman theme apply; do not edit. */",
    ]
    for name, hex_value in ctx["colors"].items():
        lines.append(f"@define-color {name} {hex_value};")
    lines.append(f"@define-color accent {ctx['primary_hex']};")
    lines.append(f"@define-color accent_secondary {ctx['secondary_hex']};")
    (tmp / "palette.css").write_text("\n".join(lines) + "\n")


def _write_palette_lua(tmp, ctx):
    # Semantic keys only: hyprland.lua merges this over its Mocha
    # fallback, so every key here must stay in sync with SHEDOS_THEME.
    def rgba(hex_value, alpha):
        return f"rgba({hex_value.lstrip('#')}{alpha})"

    colors = ctx["colors"]
    lines = [
        f"-- output_schema_version = {SCHEMA_VERSION}",
        "-- Auto-generated by shedman theme apply; do not edit.",
        "-- Loaded by ~/.config/hypr/hyprland.lua into SHEDOS_THEME.",
        "return {",
        f'    active_border1  = "{rgba(ctx["primary_hex"], "ee")}",',
        f'    active_border2  = "{rgba(ctx["secondary_hex"], "ee")}",',
        f'    inactive_border = "{rgba(colors["surface2"], "aa")}",',
        f'    shadow          = "{rgba(colors["base"], "ee")}",',
        "}",
    ]
    (tmp / "palette.lua").write_text("\n".join(lines) + "\n")


def _write_greeter_toml(tmp, ctx, target):
    doc = tomlkit.document()
    doc["output_schema_version"] = SCHEMA_VERSION
    # The desktop wallpaper daemon (awww) reads `wallpaper`; lock-screen
    # consumers (greeter, shedos-screensaver --mode=lock) read
    # `wallpaper_blurred` so the desktop stays sharp while the lock
    # surface is softened.
    doc["wallpaper"] = str(target / "wallpaper.png")
    doc["wallpaper_blurred"] = str(target / "wallpaper-blurred.png")
    fonts = tomlkit.table()
    fonts["ui"] = ctx["font_ui"]
    fonts["mono"] = ctx["font_mono"]
    doc["fonts"] = fonts
    colors = tomlkit.table()
    colors["base"] = ctx["colors"]["base"]
    colors["text"] = ctx["colors"]["text"]
    colors["accent"] = ctx["primary_hex"]
    colors["red"] = ctx["colors"]["red"]
    # Extended tokens for the shedos-power overlay (prompt-ui Theme
    # defaults cover them when an older render lacks these keys).
    colors["accent_secondary"] = ctx["secondary_hex"]
    colors["yellow"] = ctx["colors"]["yellow"]
    colors["mantle"] = ctx["colors"]["mantle"]
    colors["surface0"] = ctx["colors"]["surface0"]
    colors["surface2"] = ctx["colors"]["surface2"]
    colors["overlay1"] = ctx["colors"]["overlay1"]
    doc["colors"] = colors
    (tmp / "greeter.toml").write_text(tomlkit.dumps(doc))


def _write_kitty_colors(tmp, ctx):
    c = ctx["colors"]
    accent = ctx["primary_hex"]
    lines = [
        f"# output_schema_version = {SCHEMA_VERSION}",
        "# Auto-generated by shedman theme apply; do not edit.",
        "# Included by ~/.config/kitty/kitty.conf.",
        "",
        f"foreground              {c['text']}",
        f"background              {c['base']}",
        f"selection_foreground    {c['base']}",
        f"selection_background    {c['rosewater']}",
        "",
        f"cursor                  {c['rosewater']}",
        f"cursor_text_color       {c['base']}",
        "",
        f"url_color               {c['rosewater']}",
        "",
        f"active_border_color     {accent}",
        f"inactive_border_color   {c['overlay0']}",
        f"bell_border_color       {c['yellow']}",
        "",
        f"active_tab_foreground   {c['crust']}",
        f"active_tab_background   {accent}",
        f"inactive_tab_foreground {c['text']}",
        f"inactive_tab_background {c['mantle']}",
        f"tab_bar_background      {c['crust']}",
        "",
        f"mark1_foreground {c['base']}",
        f"mark1_background {c['lavender']}",
        f"mark2_foreground {c['base']}",
        f"mark2_background {ctx['secondary_hex']}",
        f"mark3_foreground {c['base']}",
        f"mark3_background {c['sapphire']}",
        "",
        f"color0 {c['surface1']}",
        f"color8 {c['surface2']}",
        f"color1 {c['red']}",
        f"color9 {c['red']}",
        f"color2  {c['green']}",
        f"color10 {c['green']}",
        f"color3  {c['yellow']}",
        f"color11 {c['yellow']}",
        f"color4  {c['blue']}",
        f"color12 {c['blue']}",
        f"color5  {c['pink']}",
        f"color13 {c['pink']}",
        f"color6  {c['teal']}",
        f"color14 {c['teal']}",
        f"color7  {c['subtext1']}",
        f"color15 {c['subtext0']}",
    ]
    (tmp / "kitty-colors.conf").write_text("\n".join(lines) + "\n")


def _write_mako_colors(tmp, ctx):
    c = ctx["colors"]
    accent = ctx["primary_hex"]
    lines = [
        f"# output_schema_version = {SCHEMA_VERSION}",
        "# Auto-generated by shedman theme apply; do not edit.",
        "# Included by ~/.config/mako/config as its last global line; the",
        "# urgency sections here carry the colors, the skel sections keep",
        "# the timeouts.",
        f"background-color={c['base']}dd",
        f"text-color={c['text']}",
        f"border-color={accent}",
        "",
        "[urgency=low]",
        f"border-color={c['subtext0']}",
        "",
        "[urgency=normal]",
        f"border-color={accent}",
        "",
        "[urgency=critical]",
        f"border-color={c['red']}",
        f"background-color={c['base']}ff",
        f"text-color={c['red']}",
    ]
    (tmp / "mako-colors.conf").write_text("\n".join(lines) + "\n")


def _write_fzf_zsh(tmp, ctx):
    c = ctx["colors"]
    accent = ctx["primary_hex"]
    secondary = ctx["secondary_hex"]
    lines = [
        f"# output_schema_version = {SCHEMA_VERSION}",
        "# Auto-generated by shedman theme apply; do not edit.",
        "# Sourced by the skel .zshrc; sets the fzf colors from the theme.",
        'export FZF_DEFAULT_OPTS=" \\',
        f"--color=bg+:{c['surface0']},bg:{c['base']}"
        f",spinner:{c['rosewater']},hl:{c['red']} \\",
        f"--color=fg:{c['text']},header:{c['red']}"
        f",info:{secondary},pointer:{c['rosewater']} \\",
        f"--color=marker:{c['rosewater']},fg+:{c['text']}"
        f",prompt:{accent},hl+:{c['red']} \\",
        "--border='rounded' --border-label='' --preview-window='border-rounded' \\",
        "--prompt=' ' --marker='\U000f0e1e ' --pointer=' ' --separator='─'\"",
    ]
    (tmp / "fzf.zsh").write_text("\n".join(lines) + "\n")


def _write_fzf_bash(tmp, ctx):
    # Identical option string to fzf.zsh — a plain export sources in both
    # shells — with only the header naming its consumer.
    zsh = (tmp / "fzf.zsh").read_text().splitlines()
    lines = [
        f"# output_schema_version = {SCHEMA_VERSION}",
        "# Auto-generated by shedman theme apply; do not edit.",
        "# Sourced by the skel .bashrc; sets the fzf colors from the theme.",
    ] + [l for l in zsh if not l.startswith("#")]
    (tmp / "fzf.bash").write_text("\n".join(lines) + "\n")


def _write_starship_toml(tmp, ctx):
    c = ctx["colors"]
    pal = {
        "os_fg": c["crust"],
        "os_bg": c["subtext1"],
        "dir_fg": c["text"],
        "dir_bg": ctx["primary_hex"],
        "git_fg": c["crust"],
        "git_clean_bg": c["green"],
        "rail_fg": c["subtext0"],
        "rail_bg": c["surface0"],
        "dur_fg": c["crust"],
        "dur_bg": c["yellow"],
        "time_fg": c["crust"],
        "time_bg": c["subtext1"],
        "frame": c["surface2"],
        "ok": c["green"],
        "error": c["red"],
    }
    palette_lines = "\n".join(f'{k} = "{v}"' for k, v in pal.items())
    rail = "".join(
        f'\n[{mod}]\nstyle = "fg:rail_fg bg:rail_bg"\n'
        f'format = "[](fg:rail_bg bg:time_bg)[ {content}]($style)"\n'
        for mod, content in (
            ("rust", "$symbol($version )"),
            ("golang", "$symbol($version )"),
            ("python", "$symbol($version )($virtualenv )"),
            ("nodejs", "$symbol($version )"),
            ("docker_context", "$symbol$context "),
            ("kubernetes", "$symbol$context "),
            ("terraform", "$symbol$workspace "),
            ("aws", "$symbol($profile )"),
            ("gcloud", "$symbol$account "),
        )
    )
    body = f"""# output_schema_version = {SCHEMA_VERSION}
# Auto-generated by shedman theme apply; do not edit.
# The ShedOS prompt: two lines, powerline, themed. Both shells read this
# file via the STARSHIP_CONFIG the shipped rc files export; point that
# variable at a copy to customize.

"$schema" = 'https://starship.rs/config-schema.json'
add_newline = true
palette = "shedos"

format = \"\"\"
$os[](fg:os_bg bg:dir_bg)$directory${{custom.dir_cap}}$git_branch$git_commit$git_status$fill$time$cmd_duration$jobs$direnv$rust$golang$python$nodejs$docker_context$kubernetes$terraform$aws$gcloud$username$hostname[─╮](fg:frame)
$character\"\"\"

[palettes.shedos]
{palette_lines}

[os]
disabled = false
style = "fg:os_fg bg:os_bg"
format = "[ $symbol ]($style)"

[os.symbols]
Arch = "\U000f0303"

[directory]
style = "fg:dir_fg bg:dir_bg"
format = "[ $path ]($style)"
home_symbol = " ~"
truncation_length = 4
truncate_to_repo = false
truncation_symbol = "…/"

[directory.substitutions]
" ~/" = " ~/"

[git_branch]
style = "fg:git_fg bg:git_clean_bg"
format = "[](fg:dir_bg bg:git_clean_bg)[ $symbol$branch ]($style)"
symbol = " "

[git_commit]
style = "fg:git_fg bg:git_clean_bg"
format = "[](fg:dir_bg bg:git_clean_bg)[ @$hash ]($style)"

[git_status]
style = "fg:git_fg bg:git_clean_bg"
format = "[$all_status$ahead_behind]($style)[](fg:git_clean_bg)"
conflicted = "~$count "
ahead = "⇡$count "
behind = "⇣$count "
diverged = "⇣$behind_count ⇡$ahead_count "
stashed = "*$count "
modified = "!$count "
staged = "+$count "
untracked = "?$count "

[fill]
symbol = " "

[cmd_duration]
min_time = 3000
style = "fg:dur_fg bg:dur_bg"
format = "[](fg:dur_bg bg:time_bg)[$duration ]($style)"

[jobs]
style = "fg:rail_fg bg:rail_bg"
format = "[](fg:rail_bg bg:time_bg)[$symbol ]($style)"
symbol = ""

[direnv]
disabled = false
style = "fg:rail_fg bg:rail_bg"
format = "[](fg:rail_bg bg:time_bg)[$symbol$loaded ]($style)"

[time]
disabled = false
time_format = "%I:%M:%S %p"
style = "fg:time_fg bg:time_bg"
format = "[](fg:time_bg)[$time ]($style)"

[username]
show_always = false
style_user = "fg:rail_fg bg:rail_bg"
style_root = "fg:error bg:rail_bg"
format = "[](fg:rail_bg bg:time_bg)[$user ]($style)"

[hostname]
ssh_only = true
style = "fg:rail_fg bg:rail_bg"
format = "[](fg:rail_bg bg:time_bg)[@$hostname ]($style)"

[character]
success_symbol = "[❯](fg:ok)"
error_symbol = "[❯](fg:error)"

[custom.dir_cap]
when = "! git rev-parse --git-dir 2>/dev/null"
command = "true"
format = "[](fg:dir_bg)"

[status]
disabled = true
{rail}"""
    (tmp / "starship.toml").write_text(body)


def _write_gsettings_sh(tmp, ctx):
    gtk_theme = ctx["gtk_theme"]
    body = (
        "#!/usr/bin/env bash\n"
        f"# output_schema_version={SCHEMA_VERSION}\n"
        "# Auto-generated by shedman theme apply; do not edit.\n"
        f'gsettings set org.gnome.desktop.interface gtk-theme "{gtk_theme}"\n'
        'gsettings set org.gnome.desktop.interface icon-theme "Papirus-Dark"\n'
        'gsettings set org.gnome.desktop.interface cursor-theme "Adwaita"\n'
        'gsettings set org.gnome.desktop.interface color-scheme "prefer-dark"\n'
        f'gsettings set org.gnome.desktop.interface font-name "{ctx["font_ui"]}"\n'
        # Point nautilus-open-any-terminal at kitty (its default is
        # gnome-terminal); guarded — the schema ships only with the extension.
        "gsettings list-schemas 2>/dev/null"
        " | grep -qx com.github.stunkymonkey.nautilus-open-any-terminal"
        " && gsettings set com.github.stunkymonkey.nautilus-open-any-terminal"
        ' terminal "kitty"\n'
        "\n"
        '# libadwaita ignores gtk-theme-name; importing the theme\'s\n'
        '# gtk-4.0 stylesheet here pulls the Catppuccin overrides into\n'
        '# libadwaita\'s style cascade so Nautilus / file-chooser /\n'
        '# every libadwaita app picks up the accent.\n'
        'mkdir -p "$HOME/.config/gtk-4.0"\n'
        f'cat > "$HOME/.config/gtk-4.0/gtk.css" <<EOF\n'
        f'@import url("file:///usr/share/themes/{gtk_theme}/gtk-4.0/gtk.css");\n'
        'EOF\n'
    )
    (tmp / "gsettings.sh").write_text(body)
    (tmp / "gsettings.sh").chmod(0o755)


def _resolve_blurred_companion(wallpaper):
    """Return path to a sibling -blurred file if one exists, else None."""
    p = Path(wallpaper)
    if p.stem.endswith("-blurred"):
        return p
    sibling = p.parent / f"{p.stem}-blurred{p.suffix}"
    if sibling.is_file():
        return sibling
    return None


def _write_wallpaper_link(tmp, ctx):
    """Write wallpaper.png (sharp, for awww) and wallpaper-blurred.png
    (softened, for greeter / lock screen). The sharp file is always a
    symlink to the source; the blurred companion symlinks to a shipped
    sibling when present, otherwise it's a real file generated via
    `magick … -blur`.
    """
    sharp = tmp / "wallpaper.png"
    if sharp.exists() or sharp.is_symlink():
        sharp.unlink()
    sharp.symlink_to(ctx["wallpaper"])

    blurred = tmp / "wallpaper-blurred.png"
    if blurred.exists() or blurred.is_symlink():
        blurred.unlink()

    sibling = _resolve_blurred_companion(ctx["wallpaper"])
    if sibling is not None:
        blurred.symlink_to(sibling)
        return

    # No shipped -blurred companion; generate one. The result is a
    # real file (not a symlink) so the lock screen has something to
    # render even if the source is later moved or deleted.
    try:
        subprocess.run(
            ["magick", str(ctx["wallpaper"]),
             "-blur", WALLPAPER_BLUR_KERNEL, str(blurred)],
            check=True,
            capture_output=True,
            text=True,
        )
    except FileNotFoundError as e:
        raise ThemeRenderError(
            f"imagemagick not installed; cannot blur {ctx['wallpaper']}: {e}"
        )
    except subprocess.CalledProcessError as e:
        raise ThemeRenderError(
            f"failed to blur {ctx['wallpaper']}: "
            f"{e.stderr.strip() or e.stdout.strip() or 'magick exited non-zero'}"
        )


def _write_applied_at(tmp):
    (tmp / ".applied-at").write_text(f"{int(time.time())}\n")


def _validate_outputs(tmp):
    """Refuse the swap if any output failed validation. Returns list of errors."""
    errors = []
    expected = [
        "palette.lua", "palette.conf", "palette.css",
        "kitty-colors.conf", "mako-colors.conf", "fzf.zsh", "fzf.bash",
        "starship.toml", "greeter.toml", "gsettings.sh",
    ]
    for name in expected:
        path = tmp / name
        if not path.is_file():
            errors.append(f"{name} missing")
            continue
        if path.stat().st_size == 0:
            errors.append(f"{name} is empty")

    wallpaper = tmp / "wallpaper.png"
    if not wallpaper.is_symlink():
        errors.append("wallpaper.png is not a symlink")
    else:
        resolved = wallpaper.resolve()
        if not resolved.is_file():
            errors.append(f"wallpaper symlink target {resolved} is not readable")

    blurred = tmp / "wallpaper-blurred.png"
    if not blurred.is_file():
        if blurred.is_symlink():
            errors.append(
                f"wallpaper-blurred symlink target "
                f"{blurred.resolve()} is not readable"
            )
        else:
            errors.append("wallpaper-blurred.png missing")

    if (tmp / "greeter.toml").is_file():
        try:
            doc = tomlkit.parse((tmp / "greeter.toml").read_text())
            if doc.get("output_schema_version") != SCHEMA_VERSION:
                errors.append(
                    f"greeter.toml schema version != {SCHEMA_VERSION}"
                )
            for required in ("wallpaper", "fonts", "colors"):
                if required not in doc:
                    errors.append(f"greeter.toml missing [{required}]")
        except Exception as e:
            errors.append(f"greeter.toml parse failure: {e}")

    if (tmp / "palette.css").is_file():
        text = (tmp / "palette.css").read_text()
        if "@define-color" not in text:
            errors.append("palette.css has no @define-color directives")

    return errors


def render_theme(system_doc: dict, etc_root: Path = ETC_ROOT,
                 share_root: Path = SHARE_ROOT,
                 dry_run: bool = False) -> Path:
    """Render the active theme. Returns the path to the live current/ dir.

    On dry_run=True, writes outputs to a temp dir and returns that path
    (caller is responsible for inspection + cleanup).
    """
    ctx = _resolve_theme_inputs(system_doc, etc_root, share_root)

    target = etc_root / "shedos" / "themes" / "current"
    tmp = etc_root / "shedos" / "themes" / "current.tmp"
    if dry_run:
        # Use a sibling dir so reldir math (greeter.toml's wallpaper path)
        # still resolves under the same parent.
        tmp = etc_root / "shedos" / "themes" / "current.dryrun"
    if tmp.exists():
        shutil.rmtree(tmp)
    tmp.mkdir(parents=True)

    write_errors = []
    writers = [
        ("palette.lua", lambda: _write_palette_lua(tmp, ctx)),
        ("palette.conf", lambda: _write_palette_conf(tmp, ctx)),
        ("palette.css", lambda: _write_palette_css(tmp, ctx)),
        ("kitty-colors.conf", lambda: _write_kitty_colors(tmp, ctx)),
        ("mako-colors.conf", lambda: _write_mako_colors(tmp, ctx)),
        ("fzf.zsh", lambda: _write_fzf_zsh(tmp, ctx)),
        ("fzf.bash", lambda: _write_fzf_bash(tmp, ctx)),
        ("starship.toml", lambda: _write_starship_toml(tmp, ctx)),
        ("greeter.toml", lambda: _write_greeter_toml(tmp, ctx, target)),
        ("gsettings.sh", lambda: _write_gsettings_sh(tmp, ctx)),
        ("wallpaper.png", lambda: _write_wallpaper_link(tmp, ctx)),
    ]
    for name, fn in writers:
        try:
            fn()
        except Exception as e:
            write_errors.append(f"{name}: {e}")

    validate_errors = _validate_outputs(tmp)
    all_errors = write_errors + validate_errors

    if all_errors:
        msg = "; ".join(all_errors)
        if dry_run:
            shutil.rmtree(tmp, ignore_errors=True)
        else:
            shutil.rmtree(tmp, ignore_errors=True)
        raise ThemeRenderError(f"theme outputs failed validation: {msg}")

    _write_applied_at(tmp)

    if dry_run:
        return tmp

    # Swap via a sibling -old name so there is never a moment with no
    # current/ at all (consumers dereference it at arbitrary times).
    old = target.with_name(target.name + ".old")
    if old.is_dir():
        shutil.rmtree(old)
    elif old.exists() or old.is_symlink():
        old.unlink()
    if target.exists() or target.is_symlink():
        target.rename(old)
    tmp.rename(target)
    if old.is_dir():
        shutil.rmtree(old, ignore_errors=True)
    elif old.exists() or old.is_symlink():
        old.unlink()
    return target


def _check(system_toml_path: Path, etc_root: Path, share_root: Path) -> int:
    """Validate inputs without writing any output."""
    if not system_toml_path.is_file():
        print(f"theme_renderer --check: {system_toml_path} not found",
              file=sys.stderr)
        return 1
    try:
        doc = tomlkit.parse(system_toml_path.read_text())
        _resolve_theme_inputs(doc, etc_root, share_root)
    except (tomlkit_exc.TOMLKitError, ThemeRenderError) as e:
        print(f"theme_renderer --check: {e}", file=sys.stderr)
        return 1
    print("theme inputs valid.")
    return 0


def _main() -> int:
    parser = argparse.ArgumentParser(
        prog="theme_renderer",
        description="ShedOS theme reconciler.",
    )
    parser.add_argument(
        "--check", action="store_true",
        help="Validate /etc/shedos/system.toml + the named palette without "
             "writing anything. Mirrors `bump-version.sh --check`.",
    )
    parser.add_argument(
        "--dry-run", action="store_true",
        help="Render to a temp dir (current.dryrun/) instead of swapping. "
             "Useful for inspecting what `shedman theme apply` would do.",
    )
    args = parser.parse_args()

    # The two roots the suites point somewhere harmless; a box never sets them.
    etc_root = Path(os.environ.get("SHEDOS_THEME_ETC_ROOT", ETC_ROOT))
    share_root = Path(os.environ.get("SHEDOS_THEME_SHARE_ROOT", SHARE_ROOT))
    sys_toml_path = etc_root / "shedos" / "system.toml"

    if args.check:
        return _check(sys_toml_path, etc_root, share_root)

    if not sys_toml_path.is_file():
        print(f"theme_renderer: {sys_toml_path} not found; skipping",
              file=sys.stderr)
        return 0

    doc = tomlkit.parse(sys_toml_path.read_text())
    try:
        rendered = render_theme(doc, etc_root=etc_root,
                                share_root=share_root, dry_run=args.dry_run)
    except ThemeRenderError as e:
        print(f"theme_renderer: {e}", file=sys.stderr)
        return 1

    if args.dry_run:
        print(f"dry-run rendered to {rendered}")
    else:
        print(f"theme rendered to {rendered}")
    return 0


if __name__ == "__main__":
    sys.exit(_main())
