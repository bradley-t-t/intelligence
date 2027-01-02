// Prints the SVG of a QR code for one address: node QRCodeService.mjs <text>
//
// QREncoderUtility.mjs beside this is a copy of the taylorurl.com free QR tool's encoder
// (src/app/tools/lib/qr.js), which its suite holds module for module against
// qrencode. The drawing is that tool's qrSvg, cut down to the one colour pair
// a white sheet needs. Medium correction, the tool's own default, survives a
// fold or a thumb over a corner.
import { encodeQr } from './QREncoderUtility.mjs'

const QUIET_MODULES = 4

const text = process.argv[2]
if (!text) {
  process.stderr.write('usage: node QRCodeService.mjs <text>\n')
  process.exit(1)
}

const grid = encodeQr(text, { level: 'M' })
const span = grid.size + QUIET_MODULES * 2
let path = ''
for (let row = 0; row < grid.size; row += 1) {
  for (let column = 0; column < grid.size; column += 1) {
    if (grid.modules[row][column]) {
      path += `M${column + QUIET_MODULES} ${row + QUIET_MODULES}h1v1h-1z`
    }
  }
}
process.stdout.write(
  `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 ${span} ${span}" shape-rendering="crispEdges">` +
    `<rect width="${span}" height="${span}" fill="#ffffff"/><path d="${path}" fill="#0a0a0a"/></svg>`
)
