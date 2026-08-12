#!/usr/bin/env bash
# Guard the theme renderer: the outputs it writes, the palettes it accepts,
# where it finds them, and the swap the desktop watches for. Rendering runs
# against a scratch etc-root, never the live system.
set -uo pipefail

here=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
repo_root=$(cd -- "$here/../.." && pwd)
renderer=$repo_root/tree/usr/lib/shedos/theme_renderer.py
palette_module=$repo_root/tree/usr/lib/shedos/shedos_palette.py
# The palettes this package renders ship from shedos-theme-catppuccin, which is
# a dependency, so they are read where that package installs them.
palettes=${SHEDOS_TEST_PALETTES:-/usr/share/shedos/themes/palettes}

pass=0; fail=0; failures=()
_ok()   { printf 'ok: %s\n' "$1"; pass=$((pass + 1)); }
_fail() { printf 'FAIL: %s — %s\n' "$1" "$2" >&2; failures+=("$1"); fail=$((fail + 1)); }
_summary() {
    echo; echo "theme-render: $pass/$((pass + fail)) passed"
    if (( fail > 0 )); then printf '  %s\n' "${failures[@]}" >&2; exit 1; fi
    exit 0
}

command -v python3 >/dev/null || { echo "SKIP: no python3"; exit 0; }

if ! compgen -G "$palettes/*.toml" >/dev/null; then
    _fail R0_the_palettes_are_installed "no *.toml in $palettes"
    _summary
fi
_ok R0_the_palettes_are_installed

work=$(mktemp -d); trap 'rm -rf "$work"' EXIT

# Scratch roots: the palettes where a theme package puts them, plus a
# wallpaper stand-in.
mkdir -p "$work/etc/shedos/themes" "$work/share/shedos/themes/palettes" "$work/wall"
cp "$palettes"/*.toml "$work/share/shedos/themes/palettes/"
magick -size 8x8 xc:black "$work/wall/w.png" 2>/dev/null \
    || { echo "SKIP: magick unavailable"; exit 0; }

# $1=palette $2=etc-root $3=share-root; prints the rendered directory.
render_one() {
    python3 - "$renderer" "${2:-$work/etc}" "$1" "$work/wall/w.png" \
             "${3:-$work/share}" <<'PY'
import importlib.util, sys
from pathlib import Path
renderer, etc_root, palette, wallpaper, share_root = sys.argv[1:6]
spec = importlib.util.spec_from_file_location("theme_renderer", renderer)
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)
doc = {"theme": {"palette": palette, "wallpaper": wallpaper}}
print(mod.render_theme(doc, etc_root=Path(etc_root),
                       share_root=Path(share_root), dry_run=True))
PY
}

# A snippet against the module, for the questions that are about the contract
# rather than about a rendered file.
ask() {
    python3 - "$renderer" "$palette_module" "$work" 2>&1
}

for pal in "$work/share/shedos/themes/palettes"/*.toml; do
    name=$(basename "$pal" .toml)
    out=$(render_one "$name" 2>"$work/err") || {
        _fail "R1_render_${name}" "$(tail -2 "$work/err")"
        continue
    }
    if [[ -f $out/starship.toml && -f $out/fzf.bash ]]; then
        _ok "R1_render_${name}_emits_prompt_outputs"
    else
        _fail "R1_render_${name}_emits_prompt_outputs" "missing starship.toml or fzf.bash in $out"
        continue
    fi

    # Real-parser proof + palette closure: every color name the format
    # references must exist in the palette block.
    if python3 - "$out/starship.toml" <<'PY'
import sys, tomllib, re
cfg = tomllib.load(open(sys.argv[1], "rb"))
assert cfg.get("palette") == "shedos", "palette key"
pal = cfg["palettes"]["shedos"]
text = open(sys.argv[1]).read()
used = set(re.findall(r'(?:fg|bg):([a-z_]+)', text))
missing = used - set(pal)
assert not missing, f"palette missing: {missing}"
PY
    then
        _ok "R2_${name}_palette_covers_format"
    else
        _fail "R2_${name}_palette_covers_format" "tomllib/palette check failed"
    fi

    if bash -n "$out/fzf.bash" 2>/dev/null && grep -q 'FZF_DEFAULT_OPTS' "$out/fzf.bash"; then
        _ok "R3_${name}_fzf_bash_is_bash"
    else
        _fail "R3_${name}_fzf_bash_is_bash" "bash -n or content check failed"
    fi
    rm -rf "$out"
done

# starship itself must accept the rendered config (real parser, not tomllib).
# print-config exits 0 on bad module keys and only warns on stderr, so an
# empty stderr is part of the contract.
out=$(render_one "catppuccin-mocha-blue" 2>/dev/null)
if [[ -f $out/starship.toml ]] \
   && STARSHIP_CONFIG="$out/starship.toml" starship print-config >/dev/null 2>"$work/serr" \
   && [[ ! -s $work/serr ]]; then
    _ok R4_starship_accepts_the_rendered_config
else
    _fail R4_starship_accepts_the_rendered_config "$(tail -2 "$work/serr")"
fi
rm -rf "$out"

# --- the search path -------------------------------------------------------

mkdir -p "$work/etc/shedos/themes/palettes"
sed 's/^base .*/base       = "#0a0b10"/' \
    "$work/share/shedos/themes/palettes/catppuccin-mocha-blue.toml" \
    > "$work/etc/shedos/themes/palettes/catppuccin-mocha-blue.toml"
cp "$work/share/shedos/themes/palettes/catppuccin-mocha-green.toml" \
    "$work/etc/shedos/themes/palettes/local-only.toml"

out=$(render_one "catppuccin-mocha-blue" 2>"$work/err")
if grep -q '^\$base = rgba(0a0b10ff)$' "$out/palette.conf" 2>/dev/null; then
    _ok S1_a_palette_in_etc_wins_over_the_one_it_shadows
else
    _fail S1_a_palette_in_etc_wins_over_the_one_it_shadows "$(grep '^\$base' "$out/palette.conf" 2>/dev/null)"
fi
rm -rf "$out"

if listed=$(ask <<'PY'
import importlib.util, sys
from pathlib import Path
spec = importlib.util.spec_from_file_location("theme_renderer", sys.argv[1])
mod = importlib.util.module_from_spec(spec); spec.loader.exec_module(mod)
work = Path(sys.argv[3])
found = mod.available_palettes(work / "etc", work / "share")
names = sorted(found)
assert names.count("catppuccin-mocha-blue") == 1, "listed twice"
assert "local-only" in names, "the etc-only palette is not listed"
assert {"catppuccin-mocha-green", "catppuccin-mocha-mauve"} <= set(names), "share palettes missing"
assert str(found["catppuccin-mocha-blue"]).startswith(str(work / "etc")), "etc did not win"
print(" ".join(names))
PY
); then
    _ok S2_the_listing_is_the_union_of_both_roots
else
    _fail S2_the_listing_is_the_union_of_both_roots "$listed"
fi
rm -rf "$work/etc/shedos/themes/palettes"

# --- the required token set ------------------------------------------------

if err=$(ask <<'PY'
import importlib.util, sys, tomllib
from pathlib import Path
spec = importlib.util.spec_from_file_location("theme_renderer", sys.argv[1])
mod = importlib.util.module_from_spec(spec); spec.loader.exec_module(mod)
assert len(mod.REQUIRED_TOKENS) == 26, f"{len(mod.REQUIRED_TOKENS)} tokens"
for path in sorted((Path(sys.argv[3]) / "share/shedos/themes/palettes").glob("*.toml")):
    colors = tomllib.load(open(path, "rb"))["colors"]
    missing = mod.REQUIRED_TOKENS - set(colors)
    assert not missing, f"{path.stem} is missing {sorted(missing)}"
PY
); then
    _ok T1_every_shipped_palette_carries_the_required_tokens
else
    _fail T1_every_shipped_palette_carries_the_required_tokens "$(tail -1 <<<"$err")"
fi

mkdir -p "$work/etc/shedos/themes/palettes"
grep -v '^peach' "$work/share/shedos/themes/palettes/catppuccin-mocha-blue.toml" \
    > "$work/etc/shedos/themes/palettes/no-peach.toml"
if err=$(render_one no-peach 2>&1 >/dev/null); then
    _fail T2_a_palette_missing_a_token_is_refused "it rendered"
elif grep -q "does not define peach" <<<"$err"; then
    _ok T2_a_palette_missing_a_token_is_refused
else
    _fail T2_a_palette_missing_a_token_is_refused "$(tail -1 <<<"$err")"
fi

sed 's/^primary   = .*/primary   = "chartreuse"/' \
    "$work/share/shedos/themes/palettes/catppuccin-mocha-blue.toml" \
    > "$work/etc/shedos/themes/palettes/odd-accent.toml"
if err=$(render_one odd-accent 2>&1 >/dev/null); then
    _fail T3_an_accent_naming_no_colour_is_refused "it rendered"
elif grep -q "accent primary names 'chartreuse'" <<<"$err"; then
    _ok T3_an_accent_naming_no_colour_is_refused
else
    _fail T3_an_accent_naming_no_colour_is_refused "$(tail -1 <<<"$err")"
fi
rm -rf "$work/etc/shedos/themes/palettes"

# The engine holds the canonical set; shedos_palette carries a copy of it so a
# terminal UI can colour itself with no theme rendered yet. A copy that has
# drifted is a UI that degrades to colours nothing else uses.
if err=$(ask <<'PY'
import importlib.util, sys
def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec); spec.loader.exec_module(mod)
    return mod
engine = load("theme_renderer", sys.argv[1])
palette = load("shedos_palette", sys.argv[2])
copy = {k: v for k, v in palette.MOCHA.items() if k in engine.REQUIRED_TOKENS}
assert copy == engine.CANONICAL_PALETTE, sorted(
    k for k in engine.CANONICAL_PALETTE if copy.get(k) != engine.CANONICAL_PALETTE[k])
PY
); then
    _ok T4_the_compiled_in_copy_matches_the_canonical_palette
else
    _fail T4_the_compiled_in_copy_matches_the_canonical_palette "$(tail -1 <<<"$err")"
fi

# --- the GTK theme name ----------------------------------------------------

out=$(render_one "catppuccin-mocha-mauve" 2>/dev/null)
if grep -q 'gtk-theme "catppuccin-mocha-mauve-standard+default"' "$out/gsettings.sh"; then
    _ok G1_with_no_metadata_the_name_is_derived_from_the_accent
else
    _fail G1_with_no_metadata_the_name_is_derived_from_the_accent "$(grep gtk-theme "$out/gsettings.sh")"
fi
rm -rf "$out"

mkdir -p "$work/share/shedos/themes/metadata"
cat > "$work/share/shedos/themes/metadata/a-theme.toml" <<'EOF'
[palettes.catppuccin-mocha-mauve]
gtk-theme = "some-other-theme"
EOF
out=$(render_one "catppuccin-mocha-mauve" 2>/dev/null)
if grep -q 'gtk-theme "some-other-theme"' "$out/gsettings.sh" \
   && grep -q 'themes/some-other-theme/gtk-4.0/gtk.css' "$out/gsettings.sh"; then
    _ok G2_a_palette_that_names_its_gtk_theme_gets_that_one
else
    _fail G2_a_palette_that_names_its_gtk_theme_gets_that_one "$(grep gtk-theme "$out/gsettings.sh")"
fi
rm -rf "$out"

mkdir -p "$work/etc/shedos/themes/metadata"
cat > "$work/etc/shedos/themes/metadata/local.toml" <<'EOF'
[palettes.catppuccin-mocha-mauve]
gtk-theme = "the-local-one"
EOF
out=$(render_one "catppuccin-mocha-mauve" 2>/dev/null)
if grep -q 'gtk-theme "the-local-one"' "$out/gsettings.sh"; then
    _ok G3_metadata_in_etc_wins_over_metadata_in_share
else
    _fail G3_metadata_in_etc_wins_over_metadata_in_share "$(grep gtk-theme "$out/gsettings.sh")"
fi
rm -rf "$out" "$work/etc/shedos/themes/metadata" "$work/share/shedos/themes/metadata"

# --- the swap the desktop watches for --------------------------------------
#
# Five Rust surfaces watch the themes directory for `current` arriving rather
# than polling its contents, so the apply has to replace the directory rather
# than write into it.
swap() {
    python3 - "$renderer" "$work/etc" "$work/wall/w.png" "$work/share" <<'PY'
import importlib.util, sys
from pathlib import Path
spec = importlib.util.spec_from_file_location("theme_renderer", sys.argv[1])
mod = importlib.util.module_from_spec(spec); spec.loader.exec_module(mod)
doc = {"theme": {"palette": "catppuccin-mocha-blue", "wallpaper": sys.argv[3]}}
print(mod.render_theme(doc, etc_root=Path(sys.argv[2]),
                       share_root=Path(sys.argv[4])))
PY
}

live=$(swap 2>"$work/err")
if [[ -d $live ]]; then
    before=$(stat -c %i "$live")
    touch "$live/left-behind"
    # A crashed render leaves this; the next one must not trip over it.
    mkdir -p "$work/etc/shedos/themes/current.tmp"
    swap >/dev/null 2>&1
    after=$(stat -c %i "$live")
    if [[ $before != "$after" && ! -e $live/left-behind ]]; then
        _ok W1_the_apply_swaps_the_directory_rather_than_writing_into_it
    else
        _fail W1_the_apply_swaps_the_directory_rather_than_writing_into_it \
            "inode $before -> $after, left-behind $( [[ -e $live/left-behind ]] && echo present || echo gone)"
    fi
    if [[ ! -e $work/etc/shedos/themes/current.tmp \
          && ! -e $work/etc/shedos/themes/current.old ]]; then
        _ok W2_nothing_is_left_beside_it
    else
        _fail W2_nothing_is_left_beside_it "$(ls "$work/etc/shedos/themes")"
    fi
    if [[ -f $live/.applied-at ]]; then
        _ok W3_the_sentinel_is_stamped
    else
        _fail W3_the_sentinel_is_stamped "no .applied-at in $live"
    fi
else
    _fail W1_the_apply_swaps_the_directory_rather_than_writing_into_it \
        "$(tail -2 "$work/err")"
fi

_summary
