// Raw DEFLATE (RFC 1951), only the reading half: the bot packs the template so that its address
// stays short. DecompressionStream does the same, but older phones do not have it.

const LENGTH_BASE = [3, 4, 5, 6, 7, 8, 9, 10, 11, 13, 15, 17, 19, 23, 27, 31, 35, 43, 51, 59, 67, 83, 99, 115, 131, 163, 195, 227, 258];
const LENGTH_EXTRA = [0, 0, 0, 0, 0, 0, 0, 0, 1, 1, 1, 1, 2, 2, 2, 2, 3, 3, 3, 3, 4, 4, 4, 4, 5, 5, 5, 5, 0];
const DISTANCE_BASE = [1, 2, 3, 4, 5, 7, 9, 13, 17, 25, 33, 49, 65, 97, 129, 193, 257, 385, 513, 769, 1025, 1537, 2049, 3073, 4097, 6145,
  8193, 12289, 16385, 24577];
const DISTANCE_EXTRA = [0, 0, 0, 0, 1, 1, 2, 2, 3, 3, 4, 4, 5, 5, 6, 6, 7, 7, 8, 8, 9, 9, 10, 10, 11, 11, 12, 12, 13, 13];
const CODE_ORDER = [16, 17, 18, 0, 8, 7, 9, 6, 10, 5, 11, 4, 12, 3, 13, 2, 14, 1, 15];

const damaged = () => new Error('damaged');

/** The canonical Huffman code of *lengths*: how many codes of each length, and the symbols in order. */
function tree(lengths) {
  const counts = new Uint16Array(16);
  for (const length of lengths) counts[length] += 1;
  counts[0] = 0;
  const offsets = new Uint16Array(16);
  for (let i = 1; i < 16; i += 1) offsets[i] = offsets[i - 1] + counts[i - 1];
  const symbols = [];
  lengths.forEach((length, symbol) => {
    if (length) {
      symbols[offsets[length]] = symbol;
      offsets[length] += 1;
    }
  });
  return { counts, symbols };
}

const FIXED_LENGTHS = tree([...Array(144).fill(8), ...Array(112).fill(9), ...Array(24).fill(7), ...Array(8).fill(8)]);
const FIXED_DISTANCES = tree(Array(30).fill(5));

/** *data* (Uint8Array) unpacked; an Error when it is damaged or longer than *max* bytes. */
export function inflateRaw(data, max = 65536) {
  const out = [];
  let at = 0;
  let bits = 0;
  let held = 0;

  function take(count) {
    while (held < count) {
      if (at >= data.length) throw damaged();
      bits |= data[at] << held;
      at += 1;
      held += 8;
    }
    const value = bits & ((1 << count) - 1);
    bits >>>= count;
    held -= count;
    return value;
  }

  function symbol({ counts, symbols }) {
    let code = 0;
    let first = 0;
    let index = 0;
    for (let length = 1; length < 16; length += 1) {
      code |= take(1);
      const count = counts[length];
      if (code - first < count) return symbols[index + code - first];
      index += count;
      first = (first + count) << 1;
      code <<= 1;
    }
    throw damaged();
  }

  function put(byte) {
    if (out.length >= max) throw damaged();
    out.push(byte);
  }

  function trees() {
    const literals = take(5) + 257;
    const distances = take(5) + 1;
    const codes = take(4) + 4;
    const lengths = Array(19).fill(0);
    for (let i = 0; i < codes; i += 1) lengths[CODE_ORDER[i]] = take(3);
    const code = tree(lengths);
    const all = [];
    while (all.length < literals + distances) {
      const found = symbol(code);
      if (found < 16) {
        all.push(found);
      } else {
        if (found === 16 && !all.length) throw damaged();
        const value = found === 16 ? all[all.length - 1] : 0;
        const times = found === 16 ? 3 + take(2) : found === 17 ? 3 + take(3) : 11 + take(7);
        for (let i = 0; i < times; i += 1) all.push(value);
      }
    }
    if (all.length > literals + distances) throw damaged();
    return [tree(all.slice(0, literals)), tree(all.slice(literals))];
  }

  let last = 0;
  while (!last) {
    last = take(1);
    const kind = take(2);
    if (kind === 0) {
      bits = 0;
      held = 0;
      if (at + 4 > data.length) throw damaged();
      const size = data[at] | (data[at + 1] << 8);
      if ((size ^ 0xffff) !== (data[at + 2] | (data[at + 3] << 8))) throw damaged();
      at += 4;
      if (at + size > data.length) throw damaged();
      for (let i = 0; i < size; i += 1) put(data[at + i]);
      at += size;
      continue;
    }
    if (kind === 3) throw damaged();
    const [literals, distances] = kind === 1 ? [FIXED_LENGTHS, FIXED_DISTANCES] : trees();
    for (;;) {
      const found = symbol(literals);
      if (found === 256) break;
      if (found < 256) {
        put(found);
        continue;
      }
      const size = found - 257;
      if (size >= LENGTH_BASE.length) throw damaged();
      const length = LENGTH_BASE[size] + take(LENGTH_EXTRA[size]);
      const far = symbol(distances);
      if (far >= DISTANCE_BASE.length) throw damaged();
      const distance = DISTANCE_BASE[far] + take(DISTANCE_EXTRA[far]);
      if (distance > out.length) throw damaged();
      for (let i = 0; i < length; i += 1) put(out[out.length - distance]);
    }
  }
  return Uint8Array.from(out);
}
