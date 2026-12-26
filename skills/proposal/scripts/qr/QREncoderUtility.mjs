/**
 * QR encoding in byte mode, versions 1 through 40.
 *
 * A QR code is a fixed grid of light and dark modules carrying the payload
 * twice over: once as the data itself and once as Reed-Solomon parity, which
 * is what lets a scanner read a code through a fingerprint or a fold. Encoding
 * runs in four movements - the payload becomes a bitstream, the bitstream is
 * split into blocks and given parity, the blocks are interleaved and laid into
 * the grid around its fixed patterns, and one of eight masks is chosen to break
 * up the runs of one colour that would otherwise confuse a scanner.
 *
 * Byte mode alone, because everything a visitor puts in is a URL or a line of
 * text: numeric and alphanumeric modes pack denser but only for inputs made
 * entirely of digits or of a 45-character subset, and choosing between three
 * modes to save a version on some inputs is complexity nobody sees.
 */
import { blankGrid, placeData, placeFunctionPatterns, writeFormatInformation, writeVersionInformation } from './QRGridUtility.mjs'
import { applyMask, penalty } from './QRMaskUtility.mjs'
import { countBits, dataCodewords, interleave, payloadCodewords, versionFor } from './QRPayloadUtility.mjs'
import { LEVELS } from './QRVersionConstants.mjs'

export { LEVELS }

/** The payload as UTF-8 bytes, which is what byte mode carries. */
const utf8 = text => Array.from(new TextEncoder().encode(text))

/** The index into the level tables for a level id, defaulting to medium. */
const levelIndex = id => {
  const found = LEVELS.findIndex(level => level.id === id)
  return found === -1 ? 1 : found
}

/**
 * The largest payload a level takes, in bytes, at the largest version. Reported
 * to a caller so a field can say what is too long before it is submitted.
 */
export function maximumBytes(levelId) {
  const level = levelIndex(levelId)
  return Math.floor((dataCodewords(40, level) * 8 - 4 - countBits(40)) / 8)
}

/**
 * Encode text as a QR grid.
 *
 * @param {string} text - The payload.
 * @param {object} [options]
 * @param {'L'|'M'|'Q'|'H'} [options.level] - Correction level, medium by default.
 * @param {number} [options.minVersion] - Floor on the version, so a code can be
 *   held at a size while its contents are still being edited.
 * @param {number} [options.mask] - Fixes the mask rather than scoring for it,
 *   which is what lets a grid be compared against a known-good one.
 * @returns {{ size: number, modules: Uint8Array[], version: number, level: string,
 *   mask: number, bytes: number }} The grid, one row per array, a module per entry.
 * @throws {RangeError} When the payload does not fit version 40 at this level.
 */
export function encodeQr(text, { level = 'M', minVersion = 1, mask: fixed } = {}) {
  const bytes = utf8(text)
  const chosen = levelIndex(level)
  const version = versionFor(bytes.length, chosen, minVersion)
  if (version === null) {
    throw new RangeError(
      `${bytes.length} characters is more than a QR code holds. Shorten it, or point the code at a web address that carries the rest.`
    )
  }

  const codewords = interleave(payloadCodewords(bytes, version, chosen), version, chosen)
  const size = version * 4 + 17

  const candidates = fixed === undefined ? [0, 1, 2, 3, 4, 5, 6, 7] : [fixed]

  let best = null
  for (const mask of candidates) {
    const grid = blankGrid(size)
    placeFunctionPatterns(grid, version)
    placeData(grid, codewords)
    applyMask(grid, mask)
    writeFormatInformation(grid, chosen, mask)
    writeVersionInformation(grid, version)

    const score = penalty(grid)
    if (best === null || score < best.score) best = { grid, score, mask }
  }

  return {
    size,
    modules: best.grid.modules,
    version,
    level: LEVELS[chosen].id,
    mask: best.mask,
    bytes: bytes.length,
  }
}
