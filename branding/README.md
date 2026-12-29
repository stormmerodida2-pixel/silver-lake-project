# SilverLake brand kit

The **Lake Sunset** logo: a gold sun setting over two silver waves, which is Lake Victoria at dusk.

## Files

| File | Use it for |
|---|---|
| `silverlake-mark.svg` | The master drawing. Vector, so it scales to any size: signage, vehicle decals, print. |
| `silverlake-mark-512.png`, `silverlake-mark-1024.png` | The mark on its own: profile pictures (WhatsApp, Facebook, Instagram, Google Business). |
| `silverlake-app-icon-1024.png` | Square, edge-to-edge version for app stores and anything that rounds the corners itself. |
| `silverlake-logo-on-navy.png` | Full logo on the brand navy: presentations, social banners. |
| `silverlake-logo-on-cream.png` | Full logo on cream: letterheads, light documents. |
| `silverlake-logo-white-transparent.png` | Full logo with white text, no background: on photos or dark backgrounds. |
| `silverlake-logo-navy-transparent.png` | Full logo with navy text, no background: on white or light backgrounds. |

The website, favicon, app icons, email header and PDF receipts all use the same drawing.

## Colours

| Name | Hex | Where |
|---|---|---|
| Navy | `#0a1730` | Mark background, text on light backgrounds |
| Deep navy | `#050d1f` | Page background |
| Gold | `#d4a537` | The sun; "Lake" on dark backgrounds |
| Dark gold | `#a3801f` | "Lake" on light backgrounds (easier to read) |
| Silver | `#cbd5e1` | Front wave; "CAR RENTALS" on dark backgrounds |
| Slate | `#7d8fae` | Back wave |
| Cream | `#f6efdd` | Light backgrounds |

## Wordmark

**Silver** in white (dark backgrounds) or navy (light backgrounds), **Lake** in gold, both in a bold
sans-serif. **CAR RENTALS** below in small capitals with wide letter spacing.

## Do

- Leave clear space around the logo of at least a quarter of the mark's height.
- Use the mark alone where space is tight (under about 120 px wide).

## Don't

- Stretch, rotate or recolour the mark, or put it on a busy photo without the navy tile.
- Add effects (shadows, outlines, gradients) or rearrange the sun and waves.

## Regenerating the images

The PNGs, favicon and app icons are rendered from the same drawing in a headless browser, so they
match exactly. If the drawing changes, update `silverlake-mark.svg` and
`frontend/src/components/SilverLakeLogo.vue` together, then re-render every image.
