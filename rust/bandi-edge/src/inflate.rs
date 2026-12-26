//! Pure safe Rust RFC 1951 raw DEFLATE decompressor with strict max-output anti-Zip-Bomb guard.

const MAX_BITS: usize = 15;

struct BitReader<'a> {
    data: &'a [u8],
    pos: usize,
    bit_buf: u64,
    bit_cnt: u32,
}

impl<'a> BitReader<'a> {
    fn new(data: &'a [u8]) -> Self {
        Self {
            data,
            pos: 0,
            bit_buf: 0,
            bit_cnt: 0,
        }
    }

    fn ensure(&mut self, n: u32) -> Result<(), String> {
        while self.bit_cnt < n {
            if self.pos >= self.data.len() {
                return Err("unexpected EOF in deflate stream".to_string());
            }
            self.bit_buf |= (self.data[self.pos] as u64) << self.bit_cnt;
            self.pos += 1;
            self.bit_cnt += 8;
        }
        Ok(())
    }

    fn read_bits(&mut self, n: u32) -> Result<u32, String> {
        if n == 0 {
            return Ok(0);
        }
        self.ensure(n)?;
        let val = (self.bit_buf & ((1u64 << n) - 1)) as u32;
        self.bit_buf >>= n;
        self.bit_cnt -= n;
        Ok(val)
    }

    fn align_byte(&mut self) {
        let drop_bits = self.bit_cnt & 7;
        self.bit_buf >>= drop_bits;
        self.bit_cnt -= drop_bits;
    }

    fn read_aligned_u16(&mut self) -> Result<u16, String> {
        let lo = self.read_bits(8)? as u16;
        let hi = self.read_bits(8)? as u16;
        Ok(lo | (hi << 8))
    }

    fn read_aligned_bytes(&mut self, len: usize, out: &mut Vec<u8>, max_out: usize) -> Result<(), String> {
        if out.len().saturating_add(len) > max_out {
            return Err("deflate output exceeds safety cap".to_string());
        }
        for _ in 0..len {
            let b = self.read_bits(8)? as u8;
            out.push(b);
        }
        Ok(())
    }
}

struct Huffman {
    counts: [u16; MAX_BITS + 1],
    symbols: Vec<u16>,
}

impl Huffman {
    fn from_lengths(lengths: &[u8]) -> Result<Self, String> {
        let mut counts = [0u16; MAX_BITS + 1];
        for &len in lengths {
            if (len as usize) > MAX_BITS {
                return Err("huffman code length > 15".to_string());
            }
            counts[len as usize] += 1;
        }
        if counts[0] as usize == lengths.len() {
            return Ok(Self {
                counts,
                symbols: Vec::new(),
            });
        }
        let mut left: i32 = 1;
        for bits in 1..=MAX_BITS {
            left <<= 1;
            left -= counts[bits] as i32;
            if left < 0 {
                return Err("oversubscribed huffman tree".to_string());
            }
        }
        let mut offsets = [0usize; MAX_BITS + 1];
        for bits in 1..MAX_BITS {
            offsets[bits + 1] = offsets[bits] + counts[bits] as usize;
        }
        let mut symbols = vec![0u16; lengths.len()];
        for (sym, &len) in lengths.iter().enumerate() {
            if len != 0 {
                let idx = offsets[len as usize];
                if idx >= symbols.len() {
                    return Err("huffman offset overflow".to_string());
                }
                symbols[idx] = sym as u16;
                offsets[len as usize] += 1;
            }
        }
        Ok(Self { counts, symbols })
    }

    fn decode(&self, reader: &mut BitReader<'_>) -> Result<u16, String> {
        let mut code: i32 = 0;
        let mut first: i32 = 0;
        let mut index: usize = 0;
        for bits in 1..=MAX_BITS {
            code |= reader.read_bits(1)? as i32;
            let count = self.counts[bits] as i32;
            if code - count < first {
                let sym_idx = index + (code - first) as usize;
                return self
                    .symbols
                    .get(sym_idx)
                    .copied()
                    .ok_or_else(|| "invalid huffman symbol index".to_string());
            }
            index += count as usize;
            first += count;
            first <<= 1;
            code <<= 1;
        }
        Err("invalid huffman code".to_string())
    }
}

fn fixed_trees() -> Result<(Huffman, Huffman), String> {
    let mut lit_lengths = [0u8; 288];
    for b in &mut lit_lengths[0..144] {
        *b = 8;
    }
    for b in &mut lit_lengths[144..256] {
        *b = 9;
    }
    for b in &mut lit_lengths[256..280] {
        *b = 7;
    }
    for b in &mut lit_lengths[280..288] {
        *b = 8;
    }
    let dist_lengths = [5u8; 32];
    Ok((
        Huffman::from_lengths(&lit_lengths)?,
        Huffman::from_lengths(&dist_lengths)?,
    ))
}

fn dynamic_trees(reader: &mut BitReader<'_>) -> Result<(Huffman, Huffman), String> {
    const ORDER: [usize; 19] = [
        16, 17, 18, 0, 8, 7, 9, 6, 10, 5, 11, 4, 12, 3, 13, 2, 14, 1, 15,
    ];
    let nlen = reader.read_bits(5)? as usize + 257;
    let ndist = reader.read_bits(5)? as usize + 1;
    let ncode = reader.read_bits(4)? as usize + 4;
    if nlen > 286 || ndist > 30 {
        return Err("invalid dynamic huffman header counts".to_string());
    }
    let mut code_lengths = [0u8; 19];
    for i in 0..ncode {
        code_lengths[ORDER[i]] = reader.read_bits(3)? as u8;
    }
    let code_tree = Huffman::from_lengths(&code_lengths)?;
    let total = nlen + ndist;
    let mut lengths = vec![0u8; total];
    let mut idx = 0usize;
    while idx < total {
        let sym = code_tree.decode(reader)?;
        if sym < 16 {
            lengths[idx] = sym as u8;
            idx += 1;
        } else {
            let (repeat_val, repeat_len) = match sym {
                16 => {
                    if idx == 0 {
                        return Err("huffman repeat without previous length".to_string());
                    }
                    (lengths[idx - 1], reader.read_bits(2)? as usize + 3)
                }
                17 => (0u8, reader.read_bits(3)? as usize + 3),
                18 => (0u8, reader.read_bits(7)? as usize + 11),
                _ => return Err("unexpected code length symbol".to_string()),
            };
            if idx + repeat_len > total {
                return Err("huffman length repeat overflow".to_string());
            }
            for _ in 0..repeat_len {
                lengths[idx] = repeat_val;
                idx += 1;
            }
        }
    }
    let lit_tree = Huffman::from_lengths(&lengths[..nlen])?;
    let dist_tree = Huffman::from_lengths(&lengths[nlen..])?;
    Ok((lit_tree, dist_tree))
}

pub fn inflate_raw(input: &[u8], max_output_bytes: usize) -> Result<Vec<u8>, String> {
    const LEN_BASE: [usize; 29] = [
        3, 4, 5, 6, 7, 8, 9, 10, 11, 13, 15, 17, 19, 23, 27, 31, 35, 43, 51, 59, 67, 83, 99, 115,
        131, 163, 195, 227, 258,
    ];
    const LEN_EXTRA: [u32; 29] = [
        0, 0, 0, 0, 0, 0, 0, 0, 1, 1, 1, 1, 2, 2, 2, 2, 3, 3, 3, 3, 4, 4, 4, 4, 5, 5, 5, 5, 0,
    ];
    const DIST_BASE: [usize; 30] = [
        1, 2, 3, 4, 5, 7, 9, 13, 17, 25, 33, 49, 65, 97, 129, 193, 257, 385, 513, 769, 1025, 1537,
        2049, 3073, 4097, 6145, 8193, 12289, 16385, 24577,
    ];
    const DIST_EXTRA: [u32; 30] = [
        0, 0, 0, 0, 1, 1, 2, 2, 3, 3, 4, 4, 5, 5, 6, 6, 7, 7, 8, 8, 9, 9, 10, 10, 11, 11, 12, 12,
        13, 13,
    ];

    let mut reader = BitReader::new(input);
    let mut out = Vec::new();
    loop {
        let bfinal = reader.read_bits(1)?;
        let btype = reader.read_bits(2)?;
        match btype {
            0 => {
                reader.align_byte();
                let len = reader.read_aligned_u16()?;
                let nlen = reader.read_aligned_u16()?;
                if len != !nlen {
                    return Err("stored block length mismatch".to_string());
                }
                reader.read_aligned_bytes(len as usize, &mut out, max_output_bytes)?;
            }
            1 | 2 => {
                let (lit_tree, dist_tree) = if btype == 1 {
                    fixed_trees()?
                } else {
                    dynamic_trees(&mut reader)?
                };
                loop {
                    let sym = lit_tree.decode(&mut reader)?;
                    if sym < 256 {
                        if out.len() >= max_output_bytes {
                            return Err("deflate output exceeds safety cap".to_string());
                        }
                        out.push(sym as u8);
                    } else if sym == 256 {
                        break;
                    } else {
                        let len_idx = (sym as usize).saturating_sub(257);
                        if len_idx >= LEN_BASE.len() {
                            return Err("invalid deflate length symbol".to_string());
                        }
                        let length =
                            LEN_BASE[len_idx] + reader.read_bits(LEN_EXTRA[len_idx])? as usize;
                        let dist_sym = dist_tree.decode(&mut reader)? as usize;
                        if dist_sym >= DIST_BASE.len() {
                            return Err("invalid deflate distance symbol".to_string());
                        }
                        let dist =
                            DIST_BASE[dist_sym] + reader.read_bits(DIST_EXTRA[dist_sym])? as usize;
                        if dist > out.len() {
                            return Err("deflate back-reference exceeds output history".to_string());
                        }
                        if out.len().saturating_add(length) > max_output_bytes {
                            return Err("deflate output exceeds safety cap".to_string());
                        }
                        for _ in 0..length {
                            let b = out[out.len() - dist];
                            out.push(b);
                        }
                    }
                }
            }
            _ => return Err("reserved deflate block type 3".to_string()),
        }
        if bfinal == 1 {
            break;
        }
    }
    Ok(out)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn inflate_fixed_huffman_hello() {
        // Raw DEFLATE of b"hello hello hello" (verified against zlib wbits=-15)
        let compressed: [u8; 10] = [
            0xcb, 0x48, 0xcd, 0xc9, 0xc9, 0x57, 0xc8, 0x40, 0x90, 0x00,
        ];
        let out = inflate_raw(&compressed, 1024).unwrap();
        assert_eq!(out, b"hello hello hello");
    }

    #[test]
    fn inflate_enforces_max_output_cap() {
        let compressed: [u8; 10] = [
            0xcb, 0x48, 0xcd, 0xc9, 0xc9, 0x57, 0xc8, 0x40, 0x90, 0x00,
        ];
        assert!(inflate_raw(&compressed, 8).is_err());
    }
}
