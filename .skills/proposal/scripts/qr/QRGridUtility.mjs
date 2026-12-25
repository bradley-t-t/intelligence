// The grid: its fixed patterns, its information bands and the data between them.
import { ALIGNMENT_CENTRES, LEVELS } from './QRVersionConstants.mjs'

// A module is 0 or 1, and `reserved` marks the ones the function patterns own
// so the data placement walks past them.
export function blankGrid(size) {
  return {
    size,
    modules: Array.from({ length: size }, () => new Uint8Array(size)),
    reserved: Array.from({ length: size }, () => new Uint8Array(size)),
  }
}

function setModule(grid, row, column, dark) {
  grid.modules[row][column] = dark ? 1 : 0
  grid.reserved[row][column] = 1
}

/** A finder pattern and the light separator around it, at one corner. */
function placeFinder(grid, row, column) {
  for (let y = -1; y <= 7; y += 1) {
    for (let x = -1; x <= 7; x += 1) {
      const atRow = row + y
      const atColumn = column + x
      if (atRow < 0 || atRow >= grid.size || atColumn < 0 || atColumn >= grid.size) continue
      const edge = Math.max(Math.abs(y - 3), Math.abs(x - 3))
      setModule(grid, atRow, atColumn, edge !== 2 && edge <= 3)
    }
  }
}

function placeAlignment(grid, row, column) {
  for (let y = -2; y <= 2; y += 1) {
    for (let x = -2; x <= 2; x += 1) {
      setModule(grid, row + y, column + x, Math.max(Math.abs(y), Math.abs(x)) !== 1)
    }
  }
}

/** The fixed patterns: finders, timing, alignment, and the one dark module. */
export function placeFunctionPatterns(grid, version) {
  const last = grid.size - 1

  placeFinder(grid, 0, 0)
  placeFinder(grid, 0, last - 6)
  placeFinder(grid, last - 6, 0)

  for (let along = 8; along < grid.size - 8; along += 1) {
    setModule(grid, 6, along, along % 2 === 0)
    setModule(grid, along, 6, along % 2 === 0)
  }

  const centres = ALIGNMENT_CENTRES[version - 1]
  for (const row of centres) {
    for (const column of centres) {
      const onFinder =
        (row === 6 && column === 6) ||
        (row === 6 && column === last - 6) ||
        (row === last - 6 && column === 6)
      if (!onFinder) placeAlignment(grid, row, column)
    }
  }

  setModule(grid, last - 7, 8, true)

  // The format bands are reserved before the data is laid and written after a
  // mask has been chosen, since which mask won is part of what they carry.
  for (let offset = 0; offset <= 8; offset += 1) {
    if (offset !== 6) {
      grid.reserved[8][offset] = 1
      grid.reserved[offset][8] = 1
    }
  }
  for (let offset = 0; offset < 8; offset += 1) {
    grid.reserved[8][last - offset] = 1
    grid.reserved[last - offset][8] = 1
  }

  if (version >= 7) {
    for (let bit = 0; bit < 18; bit += 1) {
      const row = Math.floor(bit / 3)
      const column = last - 10 + (bit % 3)
      grid.reserved[row][column] = 1
      grid.reserved[column][row] = 1
    }
  }
}

/** BCH remainder against a generator, used by both information bands. */
function bchRemainder(value, generator, width) {
  let remainder = value
  const generatorWidth = 32 - Math.clz32(generator)
  while (32 - Math.clz32(remainder) >= generatorWidth) {
    remainder ^= generator << (32 - Math.clz32(remainder) - generatorWidth)
  }
  return remainder & ((1 << width) - 1)
}

const FORMAT_GENERATOR = 0b101_0011_0111
const FORMAT_MASK = 0b101_0100_0001_0010
const VERSION_GENERATOR = 0b1_1111_0010_0101

export function writeFormatInformation(grid, level, mask) {
  const seed = (LEVELS[level].bits << 3) | mask
  const bits = ((seed << 10) | bchRemainder(seed << 10, FORMAT_GENERATOR, 10)) ^ FORMAT_MASK
  const last = grid.size - 1

  // The band is written twice so a code damaged at one corner is still
  // readable. The copies split at different bits: the one around the top-left
  // finder turns after eight, and the one spread across the other two turns
  // after seven, because the dark module already holds the place the eighth
  // would have taken.
  for (let bit = 0; bit < 15; bit += 1) {
    // The band runs most significant bit first, so the walk below counts up
    // through the positions while the value is read down from its top bit.
    const dark = ((bits >> (14 - bit)) & 1) === 1

    const near = bit < 6 ? bit : bit < 8 ? bit + 1 : bit === 8 ? 7 : 14 - bit
    if (bit < 8) grid.modules[8][near] = dark ? 1 : 0
    else grid.modules[near][8] = dark ? 1 : 0

    if (bit < 7) grid.modules[last - bit][8] = dark ? 1 : 0
    else grid.modules[8][last - 14 + bit] = dark ? 1 : 0
  }
}

export function writeVersionInformation(grid, version) {
  if (version < 7) return
  const bits = (version << 12) | bchRemainder(version << 12, VERSION_GENERATOR, 12)
  const last = grid.size - 1

  for (let bit = 0; bit < 18; bit += 1) {
    const dark = ((bits >> bit) & 1) === 1
    const row = Math.floor(bit / 3)
    const column = last - 10 + (bit % 3)
    grid.modules[row][column] = dark ? 1 : 0
    grid.modules[column][row] = dark ? 1 : 0
  }
}

/**
 * The codewords laid into whatever the function patterns left, two columns at
 * a time from the bottom right, each pair read in the opposite direction to
 * the one before it. Column six is the vertical timing line and is stepped
 * over rather than counted.
 */
export function placeData(grid, codewords) {
  let bit = 0
  let upward = true

  for (let right = grid.size - 1; right >= 1; right -= 2) {
    if (right === 6) right = 5
    for (let step = 0; step < grid.size; step += 1) {
      const row = upward ? grid.size - 1 - step : step
      for (const column of [right, right - 1]) {
        if (grid.reserved[row][column]) continue
        const byte = codewords[bit >> 3]
        grid.modules[row][column] = byte === undefined ? 0 : (byte >> (7 - (bit & 7))) & 1
        bit += 1
      }
    }
    upward = !upward
  }
}
