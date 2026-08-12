#!/usr/bin/env bash
# The verb, driven as a program against scratch roots. `sudo` is a stub that
# runs what it is handed, so nothing here needs a password or touches the
# machine outside its own temporary directory.
set -uo pipefail

here=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
repo_root=$(cd -- "$here/../.." && pwd)
verb=$repo_root/tree/usr/libexec/shedman/theme
palettes=${SHEDOS_TEST_PALETTES:-/usr/share/shedos/themes/palettes}

pass=0; fail=0; failures=()
_ok()   { printf 'ok: %s\n' "$1"; pass=$((pass + 1)); }
_fail() { printf 'FAIL: %s — %s\n' "$1" "$2" >&2; failures+=("$1"); fail=$((fail + 1)); }

command -v python3 >/dev/null || { echo "SKIP: no python3"; exit 0; }
compgen -G "$palettes/*.toml" >/dev/null \
    || { _fail V0_the_palettes_are_installed "no *.toml in $palettes"; }

work=$(mktemp -d); trap 'rm -rf "$work"' EXIT
mkdir -p "$work/etc/shedos/themes/palettes" "$work/etc/shedos/themes/post-apply.d" \
         "$work/share/shedos/themes/palettes" "$work/bin" "$work/wall"
cp "$palettes"/*.toml "$work/share/shedos/themes/palettes/"
cp "$work/share/shedos/themes/palettes/catppuccin-mocha-green.toml" \
   "$work/etc/shedos/themes/palettes/house-green.toml"
magick -size 8x8 xc:black "$work/wall/w.png" 2>/dev/null \
    || { echo "SKIP: magick unavailable"; exit 0; }

cat > "$work/etc/shedos/system.toml" <<EOF
schema = 1

[theme]
wallpaper = "$work/wall/w.png"
palette   = "catppuccin-mocha-blue"
font_ui   = "Inter 11"
font_mono = "JetBrainsMono Nerd Font"
EOF

# The verb steps up to root for the render and the write; here it steps
# nowhere.
printf '#!/usr/bin/env bash\nexec "$@"\n' > "$work/bin/sudo"
chmod +x "$work/bin/sudo"

theme() {
    PATH="$work/bin:$PATH" \
    SHEDOS_THEME_ETC_ROOT="$work/etc" \
    SHEDOS_THEME_SHARE_ROOT="$work/share" \
    SHEDOS_LIB_ROOT="$repo_root/tree/usr/lib/shedos" \
        bash "$verb" "$@"
}

listed=$(theme list 2>"$work/err")
expected=$(printf '%s\n' catppuccin-mocha-blue catppuccin-mocha-green \
    catppuccin-mocha-mauve catppuccin-mocha-pink house-green)
if [[ $listed == "$expected" ]]; then
    _ok V1_list_is_the_union_of_both_roots
else
    _fail V1_list_is_the_union_of_both_roots "$(tr '\n' ' ' <<<"$listed")"
fi

cp "$work/share/shedos/themes/palettes/catppuccin-mocha-pink.toml" \
   "$work/etc/shedos/themes/palettes/catppuccin-mocha-pink.toml"
if [[ $(theme list | grep -c '^catppuccin-mocha-pink$') == 1 ]]; then
    _ok V2_a_palette_in_both_roots_is_listed_once
else
    _fail V2_a_palette_in_both_roots_is_listed_once "$(theme list | tr '\n' ' ')"
fi
rm -f "$work/etc/shedos/themes/palettes/catppuccin-mocha-pink.toml"

if err=$(theme set palette no-such-palette 2>&1 >/dev/null); then
    _fail V3_an_unknown_palette_is_refused "it was accepted"
elif grep -q "palette 'no-such-palette' not found" <<<"$err" \
     && grep -q 'house-green' <<<"$err"; then
    _ok V3_an_unknown_palette_is_refused
else
    _fail V3_an_unknown_palette_is_refused "$(tail -1 <<<"$err")"
fi

# --- the hook contract -----------------------------------------------------

out=$(theme set palette house-green 2>"$work/err")
rendered=$work/etc/shedos/themes/current
if [[ -f $rendered/palette.conf ]] && grep -q 'house-green' "$work/etc/shedos/system.toml"; then
    _ok V4_a_palette_from_etc_is_accepted_and_rendered
else
    _fail V4_a_palette_from_etc_is_accepted_and_rendered "$(tail -2 "$work/err")"
fi

if grep -q "no hooks in $work/etc/shedos/themes/post-apply.d" "$work/err"; then
    _ok V5_an_empty_hook_directory_says_so
else
    _fail V5_an_empty_hook_directory_says_so "$(tail -2 "$work/err")"
fi

printf '#!/usr/bin/env bash\ntouch "%s/ran"\n' "$work" > "$work/etc/shedos/themes/post-apply.d/10-mark.sh"
chmod +x "$work/etc/shedos/themes/post-apply.d/10-mark.sh"
theme apply 2>"$work/err" >/dev/null
if [[ -f $work/ran ]] && ! grep -q 'no hooks in' "$work/err"; then
    _ok V6_a_hook_runs_and_the_warning_goes_away
else
    _fail V6_a_hook_runs_and_the_warning_goes_away "$(tail -2 "$work/err")"
fi

printf '#!/usr/bin/env bash\nexit 3\n' > "$work/etc/shedos/themes/post-apply.d/20-fails.sh"
chmod +x "$work/etc/shedos/themes/post-apply.d/20-fails.sh"
if theme apply 2>"$work/err" >/dev/null \
   && grep -q '20-fails.sh returned non-zero' "$work/err"; then
    _ok V7_a_failing_hook_is_reported_and_the_apply_still_succeeds
else
    _fail V7_a_failing_hook_is_reported_and_the_apply_still_succeeds "$(tail -2 "$work/err")"
fi

if theme get 2>/dev/null | grep -q '^palette = house-green$'; then
    _ok V8_get_reads_the_file_set_wrote
else
    _fail V8_get_reads_the_file_set_wrote "$(theme get 2>&1 | tr '\n' ' ')"
fi

echo
echo "theme: $pass/$((pass + fail)) passed"
if (( fail > 0 )); then printf '  %s\n' "${failures[@]}" >&2; exit 1; fi
exit 0
