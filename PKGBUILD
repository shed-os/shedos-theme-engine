# Maintainer: ShedOS <https://github.com/Theshedman/shedos>
#
# The theme reconciler: it turns a palette and a wallpaper into the files every
# themed surface on the box reads, and it owns the contract those files answer.
# The palettes themselves are data and ship from theme packages of their own.

pkgname=shedos-theme-engine
pkgver=2026.08.09
pkgrel=2
pkgdesc='The ShedOS theme reconciler and the output contract it renders'
arch=('any')
url='https://github.com/shedos-org/shedos-theme-engine'
license=('GPL-3.0-or-later')

makedepends=(
    'scdoc'            # renders man/*.scd → /usr/share/man/man1/*.1
)

depends=(
    'bash'
    'coreutils'
    'sudo'             # the render writes under /etc and the verb is a user's
    'shedman'          # the dispatcher the theme verb plugs into
    'python'
    'python-tomlkit'   # parses the palette and rewrites [theme] in place
    'imagemagick'      # blurs a wallpaper that ships no -blurred sibling
    'shedos-theme-catppuccin'  # the palette DEFAULT_PALETTE names
)

source=("git+https://github.com/shedos-org/shedos-theme-engine.git#tag=$pkgver")
sha256sums=('SKIP')

prepare() {
    cd "$srcdir/shedos-theme-engine"

    install -d man/build
    for src in man/*.scd; do
        scdoc < "$src" > "man/build/$(basename "${src%.scd}")"
    done
}

package() {
    cd "$srcdir/shedos-theme-engine"

    install -Dm644 tree/usr/lib/shedos/theme_renderer.py \
        "$pkgdir/usr/lib/shedos/theme_renderer.py"
    install -Dm644 tree/usr/lib/shedos/shedos_palette.py \
        "$pkgdir/usr/lib/shedos/shedos_palette.py"

    local _decl _name
    for _decl in tree/usr/share/shedman/verbs.d/*.toml; do
        _name=$(sed -n 's/^name = "\(.*\)"$/\1/p' "$_decl")
        install -Dm755 "tree/usr/libexec/shedman/$_name" \
            "$pkgdir/usr/libexec/shedman/$_name"
        install -Dm644 "$_decl" \
            "$pkgdir/usr/share/shedman/verbs.d/$(basename "$_decl")"
    done

    # The hook directory is the contract, so it ships whether or not anything
    # has dropped a hook in it yet.
    install -dm755 "$pkgdir/etc/shedos/themes/post-apply.d"

    local _page
    for _page in man/build/*.1; do
        install -Dm644 "$_page" \
            "$pkgdir/usr/share/man/man1/$(basename "$_page")"
    done
}
