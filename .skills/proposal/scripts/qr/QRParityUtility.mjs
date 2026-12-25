// The Reed-Solomon parity a scanner repairs a damaged code with.
// The primitive polynomial the specification fixes for the field, and the two
// logarithm tables that turn multiplication in it into addition.
const GF_PRIMITIVE = 0x11d
const EXP = new Uint8Array(512)
const LOG = new Uint8Array(256)

for (let value = 1, power = 0; power < 255; power += 1) {
  EXP[power] = value
  LOG[value] = power
  value <<= 1
  if (value & 0x100) value ^= GF_PRIMITIVE
}
for (let power = 255; power < 512; power += 1) EXP[power] = EXP[power - 255]

/** Multiplication in GF(256). Zero has no logarithm, so it is answered first. */
function gfMultiply(a, b) {
  if (a === 0 || b === 0) return 0
  return EXP[LOG[a] + LOG[b]]
}

/**
 * The generator polynomial for `degree` parity codewords, which is the product
 * of (x - 2^i) for i below the degree. Each degree is built once and kept,
 * since a code with many blocks asks for the same one per block.
 */
const generators = new Map()

function generatorPolynomial(degree) {
  const held = generators.get(degree)
  if (held) return held

  let poly = new Uint8Array([1])
  for (let step = 0; step < degree; step += 1) {
    const next = new Uint8Array(poly.length + 1)
    for (let index = 0; index < poly.length; index += 1) {
      next[index] ^= poly[index]
      next[index + 1] ^= gfMultiply(poly[index], EXP[step])
    }
    poly = next
  }
  generators.set(degree, poly)
  return poly
}

/** The parity codewords for one block, as polynomial division's remainder. */
export function parityFor(data, count) {
  const generator = generatorPolynomial(count)
  const remainder = new Uint8Array(count)

  for (const byte of data) {
    const factor = byte ^ remainder[0]
    remainder.copyWithin(0, 1)
    remainder[count - 1] = 0
    if (factor !== 0) {
      for (let index = 0; index < count; index += 1) {
        remainder[index] ^= gfMultiply(generator[index + 1], factor)
      }
    }
  }
  return remainder
}
