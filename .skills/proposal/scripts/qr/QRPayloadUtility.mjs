// The payload as codewords, in the order they are laid into the grid.
import { parityFor } from './QRParityUtility.mjs'
import { BLOCK_COUNT, PARITY_PER_BLOCK, TOTAL_CODEWORDS } from './QRVersionConstants.mjs'

const MODE_BYTE = 0b0100

/** Data codewords a version and level leave for the payload and its header. */
export function dataCodewords(version, level) {
  const index = version - 1
  return TOTAL_CODEWORDS[index] - PARITY_PER_BLOCK[index][level] * BLOCK_COUNT[index][level]
}

/**
 * How many bits the character count takes. Byte mode spends one byte on it up
 * to version 9 and two above, which is why a payload can fit a version and not
 * the one below it by more than the module count suggests.
 */
export const countBits = version => (version < 10 ? 8 : 16)

/** The smallest version holding these bytes at this level, or null. */
export function versionFor(byteLength, level, minVersion) {
  for (let version = Math.max(1, minVersion); version <= 40; version += 1) {
    const capacity = dataCodewords(version, level) * 8 - 4 - countBits(version)
    if (byteLength * 8 <= capacity) return version
  }
  return null
}

/** A bit sink that fills codewords most significant bit first. */
function bitWriter() {
  const bytes = []
  let pending = 0
  let filled = 0

  return {
    push(value, width) {
      for (let bit = width - 1; bit >= 0; bit -= 1) {
        pending = (pending << 1) | ((value >>> bit) & 1)
        filled += 1
        if (filled === 8) {
          bytes.push(pending)
          pending = 0
          filled = 0
        }
      }
    },
    // The remainder of a part-filled codeword is zero, which is also the
    // terminator's own padding, so both are settled by the same flush.
    finish() {
      if (filled > 0) bytes.push(pending << (8 - filled))
      return bytes
    },
  }
}

/**
 * The payload as codewords: the mode, the length, the bytes, a terminator, and
 * the alternating pad the specification names for whatever room is left.
 */
export function payloadCodewords(bytes, version, level) {
  const capacity = dataCodewords(version, level)
  const writer = bitWriter()

  writer.push(MODE_BYTE, 4)
  writer.push(bytes.length, countBits(version))
  for (const byte of bytes) writer.push(byte, 8)

  const used = 4 + countBits(version) + bytes.length * 8
  writer.push(0, Math.min(4, capacity * 8 - used))

  // The pad alternates from its own first byte rather than from the payload's
  // length, so a payload ending on an odd codeword still pads 0xEC first.
  const codewords = writer.finish()
  const PAD = [0xec, 0x11]
  for (let index = 0; codewords.length < capacity; index += 1) codewords.push(PAD[index % 2])
  return codewords
}

/**
 * The codewords in the order they are laid into the grid: data blocks read a
 * column at a time, then parity blocks the same way. Interleaving is what
 * spreads a scratch across every block rather than destroying one of them.
 *
 * Blocks come in two sizes at most, and the longer ones go last, so a column
 * read that runs past the short blocks simply skips them.
 */
export function interleave(codewords, version, level) {
  const index = version - 1
  const blocks = BLOCK_COUNT[index][level]
  const parityLength = PARITY_PER_BLOCK[index][level]
  const shortLength = Math.floor(codewords.length / blocks)
  const longBlocks = codewords.length % blocks

  const data = []
  const parity = []
  let read = 0
  for (let block = 0; block < blocks; block += 1) {
    const length = shortLength + (block >= blocks - longBlocks ? 1 : 0)
    const slice = codewords.slice(read, read + length)
    read += length
    data.push(slice)
    parity.push(parityFor(slice, parityLength))
  }

  const ordered = []
  for (let column = 0; column <= shortLength; column += 1) {
    for (const block of data) if (column < block.length) ordered.push(block[column])
  }
  for (let column = 0; column < parityLength; column += 1) {
    for (const block of parity) ordered.push(block[column])
  }
  return ordered
}
