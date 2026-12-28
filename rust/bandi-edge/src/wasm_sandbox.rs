//! Zero-crate, `#![forbid(unsafe_code)]`, fuel-metered WebAssembly 1.0 MVP sandbox interpreter.
//!
//! Security guarantees (fail-closed):
//! - Zero host imports permitted (any `Import` section entry rejects with `forbidden_import`);
//! - Zero filesystem, zero network, zero environment, zero syscalls;
//! - Bounded linear memory (`<= 64` pages = 4 MiB) with per-access bounds checking;
//! - Deterministic instruction fuel metering (default 200,000, max 2,000,000) prevents infinite loops;
//! - Bounded call stack (`<= 64`) and value stack (`<= 4,096`).

use std::collections::BTreeMap;
use std::fs;
use std::path::Path;

use crate::json_util::{json_bool, json_str, json_u64, JsonValue};
use crate::sha256::sha256_hex;

pub const MAX_WASM_MODULE_BYTES: usize = 2 * 1024 * 1024; // 2 MiB
pub const MAX_MEMORY_PAGES: u32 = 64; // 4 MiB
pub const PAGE_SIZE: usize = 65_536;
pub const DEFAULT_FUEL_LIMIT: u64 = 200_000;
pub const MAX_FUEL_LIMIT: u64 = 2_000_000;
const MAX_CALL_DEPTH: usize = 64;
const MAX_VALUE_STACK: usize = 4_096;
const INPUT_BUFFER_OFFSET: usize = 1_024;

#[derive(Debug)]
pub struct WasmTrap {
    pub code: &'static str,
    pub message: String,
}

impl WasmTrap {
    fn new(code: &'static str, msg: impl Into<String>) -> Self {
        Self {
            code,
            message: msg.into(),
        }
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum ValType {
    I32,
    I64,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Val {
    I32(i32),
    I64(i64),
}

impl Val {
    fn as_i32(self) -> Result<i32, WasmTrap> {
        match self {
            Val::I32(v) => Ok(v),
            _ => Err(WasmTrap::new("type_mismatch", "预期 i32 栈值")),
        }
    }

    fn as_i64(self) -> Result<i64, WasmTrap> {
        match self {
            Val::I64(v) => Ok(v),
            _ => Err(WasmTrap::new("type_mismatch", "预期 i64 栈值")),
        }
    }

    fn to_json(self) -> JsonValue {
        match self {
            Val::I32(v) => JsonValue::Number(v.to_string()),
            Val::I64(v) => JsonValue::Number(v.to_string()),
        }
    }
}

#[derive(Debug, Clone)]
struct FuncType {
    params: Vec<ValType>,
    results: Vec<ValType>,
}

#[derive(Debug, Clone)]
struct GlobalDef {
    mutable: bool,
    init: Val,
}

#[derive(Debug, Clone)]
struct DataSeg {
    offset: usize,
    bytes: Vec<u8>,
}

#[derive(Debug, Clone)]
struct FuncBody {
    locals: Vec<ValType>,
    code: Vec<u8>,
    end_map: BTreeMap<usize, usize>,
    else_map: BTreeMap<usize, usize>,
}

#[derive(Debug)]
pub struct WasmModule {
    types: Vec<FuncType>,
    func_type_indices: Vec<usize>,
    initial_pages: u32,
    max_pages: u32,
    globals: Vec<GlobalDef>,
    func_exports: BTreeMap<String, usize>,
    has_memory_export: bool,
    bodies: Vec<FuncBody>,
    data_segments: Vec<DataSeg>,
}

struct ByteReader<'a> {
    data: &'a [u8],
    pos: usize,
}

impl<'a> ByteReader<'a> {
    fn new(data: &'a [u8]) -> Self {
        Self { data, pos: 0 }
    }

    fn remaining(&self) -> usize {
        self.data.len().saturating_sub(self.pos)
    }

    fn read_u8(&mut self) -> Result<u8, WasmTrap> {
        if self.pos >= self.data.len() {
            return Err(WasmTrap::new("invalid_wasm", "WASM 二进制截断"));
        }
        let b = self.data[self.pos];
        self.pos += 1;
        Ok(b)
    }

    fn read_bytes(&mut self, len: usize) -> Result<&'a [u8], WasmTrap> {
        let end = self
            .pos
            .checked_add(len)
            .ok_or_else(|| WasmTrap::new("invalid_wasm", "长度溢出"))?;
        if end > self.data.len() {
            return Err(WasmTrap::new("invalid_wasm", "WASM 字节段截断"));
        }
        let slice = &self.data[self.pos..end];
        self.pos = end;
        Ok(slice)
    }

    fn read_u32_leb(&mut self) -> Result<u32, WasmTrap> {
        let mut res: u32 = 0;
        let mut shift: u32 = 0;
        for _ in 0..5 {
            let b = self.read_u8()?;
            res |= ((b & 0x7f) as u32) << shift;
            if b & 0x80 == 0 {
                return Ok(res);
            }
            shift += 7;
        }
        Err(WasmTrap::new("invalid_wasm", "LEB128 u32 编码超长"))
    }

    fn read_i32_leb(&mut self) -> Result<i32, WasmTrap> {
        let mut res: i64 = 0;
        let mut shift: u32 = 0;
        for _ in 0..5 {
            let b = self.read_u8()?;
            res |= ((b & 0x7f) as i64) << shift;
            shift += 7;
            if b & 0x80 == 0 {
                if shift < 32 && (b & 0x40) != 0 {
                    res |= !0i64 << shift;
                }
                return Ok(res as i32);
            }
        }
        Err(WasmTrap::new("invalid_wasm", "LEB128 i32 编码超长"))
    }

    fn read_i64_leb(&mut self) -> Result<i64, WasmTrap> {
        let mut res: i64 = 0;
        let mut shift: u32 = 0;
        for _ in 0..10 {
            let b = self.read_u8()?;
            res |= ((b & 0x7f) as i64) << shift;
            shift += 7;
            if b & 0x80 == 0 {
                if shift < 64 && (b & 0x40) != 0 {
                    res |= !0i64 << shift;
                }
                return Ok(res);
            }
        }
        Err(WasmTrap::new("invalid_wasm", "LEB128 i64 编码超长"))
    }

    fn read_val_type(&mut self) -> Result<ValType, WasmTrap> {
        match self.read_u8()? {
            0x7f => Ok(ValType::I32),
            0x7e => Ok(ValType::I64),
            other => Err(WasmTrap::new(
                "unsupported_type",
                format!("仅支持确定性整数值类型 i32/i64，遇到 0x{:02x}", other),
            )),
        }
    }

    fn read_name(&mut self) -> Result<String, WasmTrap> {
        let len = self.read_u32_leb()? as usize;
        if len > 256 {
            return Err(WasmTrap::new("invalid_wasm", "导出标识符超长"));
        }
        let bytes = self.read_bytes(len)?;
        std::str::from_utf8(bytes)
            .map(|s| s.to_string())
            .map_err(|_| WasmTrap::new("invalid_wasm", "标识符非合法 UTF-8"))
    }

    fn read_const_init_expr(&mut self) -> Result<Val, WasmTrap> {
        let op = self.read_u8()?;
        let val = match op {
            0x41 => Val::I32(self.read_i32_leb()?),
            0x42 => Val::I64(self.read_i64_leb()?),
            _ => {
                return Err(WasmTrap::new(
                    "invalid_wasm",
                    format!("不支持的常量初始化指令 0x{:02x}", op),
                ))
            }
        };
        let end = self.read_u8()?;
        if end != 0x0b {
            return Err(WasmTrap::new("invalid_wasm", "常量初始化表达式缺少 end(0x0b)"));
        }
        Ok(val)
    }
}

pub fn decode_module(bytes: &[u8]) -> Result<WasmModule, WasmTrap> {
    if bytes.len() > MAX_WASM_MODULE_BYTES {
        return Err(WasmTrap::new("module_too_large", "WASM 模块超过 2 MiB 上限"));
    }
    if bytes.len() < 8 || &bytes[0..4] != b"\0asm" || &bytes[4..8] != &[1, 0, 0, 0] {
        return Err(WasmTrap::new(
            "invalid_wasm",
            "非法 WASM 文件头（必须为 \\0asm 版本 1）",
        ));
    }
    let mut r = ByteReader::new(&bytes[8..]);
    let mut types = Vec::new();
    let mut func_type_indices = Vec::new();
    let mut initial_pages: u32 = 0;
    let mut max_pages: u32 = 0;
    let mut globals = Vec::new();
    let mut func_exports = BTreeMap::new();
    let mut has_memory_export = false;
    let mut bodies = Vec::new();
    let mut data_segments = Vec::new();

    while r.remaining() > 0 {
        let sec_id = r.read_u8()?;
        let sec_len = r.read_u32_leb()? as usize;
        let sec_bytes = r.read_bytes(sec_len)?;
        let mut sr = ByteReader::new(sec_bytes);

        match sec_id {
            0 => {} // Custom section (metadata/debug) ignored safely
            1 => {
                let count = sr.read_u32_leb()? as usize;
                for _ in 0..count {
                    if sr.read_u8()? != 0x60 {
                        return Err(WasmTrap::new("invalid_wasm", "Type 段函数标志必须为 0x60"));
                    }
                    let p_cnt = sr.read_u32_leb()? as usize;
                    let mut params = Vec::with_capacity(p_cnt);
                    for _ in 0..p_cnt {
                        params.push(sr.read_val_type()?);
                    }
                    let r_cnt = sr.read_u32_leb()? as usize;
                    if r_cnt > 1 {
                        return Err(WasmTrap::new("unsupported_feature", "仅支持单返回值 MVP 函数"));
                    }
                    let mut results = Vec::with_capacity(r_cnt);
                    for _ in 0..r_cnt {
                        results.push(sr.read_val_type()?);
                    }
                    types.push(FuncType { params, results });
                }
            }
            2 => {
                let count = sr.read_u32_leb()?;
                if count > 0 {
                    return Err(WasmTrap::new(
                        "forbidden_import",
                        "沙箱严禁任何宿主导入函数（零文件系统/零网络/零 WASI 系统调用）",
                    ));
                }
            }
            3 => {
                let count = sr.read_u32_leb()? as usize;
                for _ in 0..count {
                    let ti = sr.read_u32_leb()? as usize;
                    if ti >= types.len() {
                        return Err(WasmTrap::new("invalid_wasm", "函数类型索引越界"));
                    }
                    func_type_indices.push(ti);
                }
            }
            5 => {
                let count = sr.read_u32_leb()?;
                if count > 1 {
                    return Err(WasmTrap::new("unsupported_feature", "仅支持单线性内存"));
                }
                if count == 1 {
                    let flags = sr.read_u8()?;
                    let init = sr.read_u32_leb()?;
                    let max = if flags & 1 != 0 {
                        sr.read_u32_leb()?
                    } else {
                        MAX_MEMORY_PAGES
                    };
                    if init > MAX_MEMORY_PAGES {
                        return Err(WasmTrap::new(
                            "memory_limit_exceeded",
                            format!("初始线性内存 {} 页超过 4 MiB（{} 页）上限", init, MAX_MEMORY_PAGES),
                        ));
                    }
                    initial_pages = init;
                    max_pages = max.min(MAX_MEMORY_PAGES);
                }
            }
            6 => {
                let count = sr.read_u32_leb()? as usize;
                for _ in 0..count {
                    let _vt = sr.read_val_type()?;
                    let mut_flag = sr.read_u8()? != 0;
                    let init = sr.read_const_init_expr()?;
                    globals.push(GlobalDef {
                        mutable: mut_flag,
                        init,
                    });
                }
            }
            7 => {
                let count = sr.read_u32_leb()? as usize;
                for _ in 0..count {
                    let name = sr.read_name()?;
                    let kind = sr.read_u8()?;
                    let idx = sr.read_u32_leb()? as usize;
                    if kind == 0 {
                        func_exports.insert(name, idx);
                    } else if kind == 2 && idx == 0 {
                        has_memory_export = true;
                    }
                }
            }
            10 => {
                let count = sr.read_u32_leb()? as usize;
                for _ in 0..count {
                    let body_len = sr.read_u32_leb()? as usize;
                    let body_slice = sr.read_bytes(body_len)?;
                    let mut br = ByteReader::new(body_slice);
                    let decl_cnt = br.read_u32_leb()? as usize;
                    let mut locals = Vec::new();
                    for _ in 0..decl_cnt {
                        let rep = br.read_u32_leb()? as usize;
                        let vt = br.read_val_type()?;
                        if locals.len().saturating_add(rep) > 1024 {
                            return Err(WasmTrap::new("invalid_wasm", "函数局部变量数量超限"));
                        }
                        for _ in 0..rep {
                            locals.push(vt);
                        }
                    }
                    let code = br.data[br.pos..].to_vec();
                    let (end_map, else_map) = precompute_control_targets(&code)?;
                    bodies.push(FuncBody {
                        locals,
                        code,
                        end_map,
                        else_map,
                    });
                }
            }
            11 => {
                let count = sr.read_u32_leb()? as usize;
                for _ in 0..count {
                    let mode = sr.read_u32_leb()?;
                    if mode != 0 {
                        return Err(WasmTrap::new("unsupported_feature", "仅支持主动线性内存数据段"));
                    }
                    let offset_val = sr.read_const_init_expr()?.as_i32()?;
                    if offset_val < 0 {
                        return Err(WasmTrap::new("memory_out_of_bounds", "数据段偏移为负"));
                    }
                    let dlen = sr.read_u32_leb()? as usize;
                    let dbytes = sr.read_bytes(dlen)?.to_vec();
                    data_segments.push(DataSeg {
                        offset: offset_val as usize,
                        bytes: dbytes,
                    });
                }
            }
            4 | 8 | 9 | 12 => {} // Table / Start / Elem / DataCount skipped safely
            _ => {
                return Err(WasmTrap::new(
                    "invalid_wasm",
                    format!("未知 WASM 段类型 {}", sec_id),
                ))
            }
        }
    }

    if func_type_indices.len() != bodies.len() {
        return Err(WasmTrap::new("invalid_wasm", "函数声明数量与函数体数量不一致"));
    }

    Ok(WasmModule {
        types,
        func_type_indices,
        initial_pages,
        max_pages,
        globals,
        func_exports,
        has_memory_export,
        bodies,
        data_segments,
    })
}

#[derive(Debug, Clone, Copy)]
enum BlockKind {
    Block,
    Loop,
    If,
}

#[derive(Debug, Clone, Copy)]
struct LabelFrame {
    kind: BlockKind,
    start_pc: usize,
    end_pc: usize,
    stack_height: usize,
    arity: usize,
}

struct SandboxVm<'a> {
    module: &'a WasmModule,
    memory: Vec<u8>,
    globals: Vec<Val>,
    fuel_remaining: u64,
    fuel_limit: u64,
    depth: usize,
}

impl<'a> SandboxVm<'a> {
    fn new(module: &'a WasmModule, fuel_limit: u64) -> Result<Self, WasmTrap> {
        let mem_bytes = (module.initial_pages as usize).saturating_mul(PAGE_SIZE);
        let mut memory = vec![0u8; mem_bytes];
        for seg in &module.data_segments {
            let end = seg
                .offset
                .checked_add(seg.bytes.len())
                .ok_or_else(|| WasmTrap::new("memory_out_of_bounds", "数据段偏移溢出"))?;
            if end > memory.len() {
                return Err(WasmTrap::new("memory_out_of_bounds", "数据段超出线性内存范围"));
            }
            memory[seg.offset..end].copy_from_slice(&seg.bytes);
        }
        let globals = module.globals.iter().map(|g| g.init).collect();
        Ok(Self {
            module,
            memory,
            globals,
            fuel_remaining: fuel_limit,
            fuel_limit,
            depth: 0,
        })
    }

    fn consume_fuel(&mut self) -> Result<(), WasmTrap> {
        if self.fuel_remaining == 0 {
            return Err(WasmTrap::new(
                "fuel_exhausted",
                format!("WASM 沙箱指令燃料耗尽（上限 {} 条指令，已阻断死循环/CPU 滥用）", self.fuel_limit),
            ));
        }
        self.fuel_remaining -= 1;
        Ok(())
    }

    fn check_addr(&self, base: i32, offset: u32, width: usize) -> Result<usize, WasmTrap> {
        let addr = (base as u32 as u64)
            .checked_add(offset as u64)
            .ok_or_else(|| WasmTrap::new("memory_out_of_bounds", "内存地址溢出"))? as usize;
        let end = addr
            .checked_add(width)
            .ok_or_else(|| WasmTrap::new("memory_out_of_bounds", "内存读取越界"))?;
        if end > self.memory.len() {
            return Err(WasmTrap::new(
                "memory_out_of_bounds",
                format!("线性内存访问越界（addr={}..{} > {}）", addr, end, self.memory.len()),
            ));
        }
        Ok(addr)
    }

    fn call_func(&mut self, func_idx: usize, args: &[Val]) -> Result<Vec<Val>, WasmTrap> {
        if self.depth >= MAX_CALL_DEPTH {
            return Err(WasmTrap::new("stack_overflow", "WASM 调用栈深度超过 64 层上限"));
        }
        let type_idx = *self
            .module
            .func_type_indices
            .get(func_idx)
            .ok_or_else(|| WasmTrap::new("invalid_wasm", "函数索引越界"))?;
        let ftype = &self.module.types[type_idx];
        if args.len() != ftype.params.len() {
            return Err(WasmTrap::new(
                "invalid_args",
                format!("函数参数数量不匹配：需要 {}，收到 {}", ftype.params.len(), args.len()),
            ));
        }
        let body = &self.module.bodies[func_idx];
        let mut locals = Vec::with_capacity(args.len() + body.locals.len());
        locals.extend_from_slice(args);
        for &vt in &body.locals {
            locals.push(match vt {
                ValType::I32 => Val::I32(0),
                ValType::I64 => Val::I64(0),
            });
        }

        self.depth += 1;
        let res = self.exec_body(
            &body.code,
            &body.end_map,
            &body.else_map,
            &mut locals,
            ftype.results.len(),
        );
        self.depth -= 1;
        res
    }

    fn exec_body(
        &mut self,
        code: &[u8],
        end_map: &BTreeMap<usize, usize>,
        else_map: &BTreeMap<usize, usize>,
        locals: &mut [Val],
        func_arity: usize,
    ) -> Result<Vec<Val>, WasmTrap> {
        let mut stack: Vec<Val> = Vec::new();
        let mut frames: Vec<LabelFrame> = vec![LabelFrame {
            kind: BlockKind::Block,
            start_pc: 0,
            end_pc: code.len().saturating_sub(1),
            stack_height: 0,
            arity: func_arity,
        }];
        let mut pc: usize = 0;

        while pc < code.len() {
            self.consume_fuel()?;
            if stack.len() > MAX_VALUE_STACK {
                return Err(WasmTrap::new("stack_overflow", "值栈超过安全上限"));
            }
            let op_pc = pc;
            let op = code[pc];
            pc += 1;

            match op {
                0x00 => return Err(WasmTrap::new("unreachable", "执行到 unreachable 指令")),
                0x01 => {} // nop
                0x02 | 0x03 | 0x04 => {
                    let bt = *code
                        .get(pc)
                        .ok_or_else(|| WasmTrap::new("invalid_wasm", "block 缺少块类型"))?;
                    pc += 1;
                    let arity = match bt {
                        0x40 => 0,
                        0x7f | 0x7e => 1,
                        _ => return Err(WasmTrap::new("unsupported_feature", "不支持的块签名")),
                    };
                    let end_pc = *end_map
                        .get(&op_pc)
                        .ok_or_else(|| WasmTrap::new("invalid_wasm", "结构化块未闭合"))?;
                    if op == 0x04 {
                        let cond = pop_val(&mut stack)?.as_i32()?;
                        if cond == 0 {
                            if let Some(&else_pc) = else_map.get(&op_pc) {
                                frames.push(LabelFrame {
                                    kind: BlockKind::If,
                                    start_pc: else_pc + 1,
                                    end_pc,
                                    stack_height: stack.len(),
                                    arity,
                                });
                                pc = else_pc + 1;
                            } else {
                                pc = end_pc + 1;
                            }
                            continue;
                        }
                    }
                    let kind = match op {
                        0x02 => BlockKind::Block,
                        0x03 => BlockKind::Loop,
                        _ => BlockKind::If,
                    };
                    frames.push(LabelFrame {
                        kind,
                        start_pc: pc,
                        end_pc,
                        stack_height: stack.len(),
                        arity,
                    });
                }
                0x05 => {
                    // Hit `else` while executing `then` branch -> jump to matching `end`
                    let frame = frames
                        .pop()
                        .ok_or_else(|| WasmTrap::new("invalid_wasm", "多余的 else"))?;
                    pc = frame.end_pc + 1;
                }
                0x0b => {
                    let frame = frames
                        .pop()
                        .ok_or_else(|| WasmTrap::new("invalid_wasm", "多余的 end"))?;
                    if frames.is_empty() {
                        break;
                    }
                    let _ = frame;
                }
                0x0c | 0x0d => {
                    let depth = read_leb_u32_at(code, &mut pc)? as usize;
                    let take = if op == 0x0d {
                        pop_val(&mut stack)?.as_i32()? != 0
                    } else {
                        true
                    };
                    if take {
                        if depth >= frames.len() {
                            return Err(WasmTrap::new("invalid_wasm", "br 深度越界"));
                        }
                        let target_idx = frames.len() - 1 - depth;
                        let target = frames[target_idx];
                        let keep = match target.kind {
                            BlockKind::Loop => 0,
                            _ => target.arity,
                        };
                        let mut carried = Vec::with_capacity(keep);
                        for _ in 0..keep {
                            carried.push(pop_val(&mut stack)?);
                        }
                        carried.reverse();
                        stack.truncate(target.stack_height);
                        stack.extend(carried);
                        match target.kind {
                            BlockKind::Loop => {
                                frames.truncate(target_idx + 1);
                                pc = target.start_pc;
                            }
                            _ => {
                                frames.truncate(target_idx);
                                if frames.is_empty() {
                                    break;
                                }
                                pc = target.end_pc + 1;
                            }
                        }
                    }
                }
                0x0f => break, // return
                0x10 => {
                    let callee = read_leb_u32_at(code, &mut pc)? as usize;
                    let ti = *self
                        .module
                        .func_type_indices
                        .get(callee)
                        .ok_or_else(|| WasmTrap::new("invalid_wasm", "call 目标越界"))?;
                    let p_len = self.module.types[ti].params.len();
                    if stack.len() < p_len {
                        return Err(WasmTrap::new("invalid_wasm", "call 参数不足"));
                    }
                    let call_args = stack.split_off(stack.len() - p_len);
                    let ret = self.call_func(callee, &call_args)?;
                    stack.extend(ret);
                }
                0x1a => {
                    let _ = pop_val(&mut stack)?;
                }
                0x1b => {
                    let c = pop_val(&mut stack)?.as_i32()?;
                    let v2 = pop_val(&mut stack)?;
                    let v1 = pop_val(&mut stack)?;
                    stack.push(if c != 0 { v1 } else { v2 });
                }
                0x20 => {
                    let idx = read_leb_u32_at(code, &mut pc)? as usize;
                    let v = *locals
                        .get(idx)
                        .ok_or_else(|| WasmTrap::new("invalid_wasm", "local.get 越界"))?;
                    stack.push(v);
                }
                0x21 => {
                    let idx = read_leb_u32_at(code, &mut pc)? as usize;
                    let v = pop_val(&mut stack)?;
                    let slot = locals
                        .get_mut(idx)
                        .ok_or_else(|| WasmTrap::new("invalid_wasm", "local.set 越界"))?;
                    *slot = v;
                }
                0x22 => {
                    let idx = read_leb_u32_at(code, &mut pc)? as usize;
                    let v = *stack
                        .last()
                        .ok_or_else(|| WasmTrap::new("invalid_wasm", "local.tee 栈空"))?;
                    let slot = locals
                        .get_mut(idx)
                        .ok_or_else(|| WasmTrap::new("invalid_wasm", "local.tee 越界"))?;
                    *slot = v;
                }
                0x23 => {
                    let idx = read_leb_u32_at(code, &mut pc)? as usize;
                    let v = *self
                        .globals
                        .get(idx)
                        .ok_or_else(|| WasmTrap::new("invalid_wasm", "global.get 越界"))?;
                    stack.push(v);
                }
                0x24 => {
                    let idx = read_leb_u32_at(code, &mut pc)? as usize;
                    if !self
                        .module
                        .globals
                        .get(idx)
                        .map(|g| g.mutable)
                        .unwrap_or(false)
                    {
                        return Err(WasmTrap::new("invalid_wasm", "尝试写不可变 global"));
                    }
                    let v = pop_val(&mut stack)?;
                    self.globals[idx] = v;
                }
                0x28 | 0x29 | 0x2c | 0x2d | 0x2e | 0x2f => {
                    let _align = read_leb_u32_at(code, &mut pc)?;
                    let offset = read_leb_u32_at(code, &mut pc)?;
                    let base = pop_val(&mut stack)?.as_i32()?;
                    match op {
                        0x28 => {
                            let a = self.check_addr(base, offset, 4)?;
                            let v = i32::from_le_bytes([
                                self.memory[a],
                                self.memory[a + 1],
                                self.memory[a + 2],
                                self.memory[a + 3],
                            ]);
                            stack.push(Val::I32(v));
                        }
                        0x29 => {
                            let a = self.check_addr(base, offset, 8)?;
                            let mut buf = [0u8; 8];
                            buf.copy_from_slice(&self.memory[a..a + 8]);
                            stack.push(Val::I64(i64::from_le_bytes(buf)));
                        }
                        0x2c => {
                            let a = self.check_addr(base, offset, 1)?;
                            stack.push(Val::I32((self.memory[a] as i8) as i32));
                        }
                        0x2d => {
                            let a = self.check_addr(base, offset, 1)?;
                            stack.push(Val::I32(self.memory[a] as i32));
                        }
                        0x2e => {
                            let a = self.check_addr(base, offset, 2)?;
                            let v = i16::from_le_bytes([self.memory[a], self.memory[a + 1]]);
                            stack.push(Val::I32(v as i32));
                        }
                        _ => {
                            let a = self.check_addr(base, offset, 2)?;
                            let v = u16::from_le_bytes([self.memory[a], self.memory[a + 1]]);
                            stack.push(Val::I32(v as i32));
                        }
                    }
                }
                0x36 | 0x37 | 0x3a | 0x3b => {
                    let _align = read_leb_u32_at(code, &mut pc)?;
                    let offset = read_leb_u32_at(code, &mut pc)?;
                    match op {
                        0x36 => {
                            let val = pop_val(&mut stack)?.as_i32()?;
                            let base = pop_val(&mut stack)?.as_i32()?;
                            let a = self.check_addr(base, offset, 4)?;
                            self.memory[a..a + 4].copy_from_slice(&val.to_le_bytes());
                        }
                        0x37 => {
                            let val = pop_val(&mut stack)?.as_i64()?;
                            let base = pop_val(&mut stack)?.as_i32()?;
                            let a = self.check_addr(base, offset, 8)?;
                            self.memory[a..a + 8].copy_from_slice(&val.to_le_bytes());
                        }
                        0x3a => {
                            let val = pop_val(&mut stack)?.as_i32()?;
                            let base = pop_val(&mut stack)?.as_i32()?;
                            let a = self.check_addr(base, offset, 1)?;
                            self.memory[a] = val as u8;
                        }
                        _ => {
                            let val = pop_val(&mut stack)?.as_i32()?;
                            let base = pop_val(&mut stack)?.as_i32()?;
                            let a = self.check_addr(base, offset, 2)?;
                            self.memory[a..a + 2].copy_from_slice(&(val as u16).to_le_bytes());
                        }
                    }
                }
                0x3f => {
                    let _mem_idx = read_leb_u32_at(code, &mut pc)?;
                    stack.push(Val::I32((self.memory.len() / PAGE_SIZE) as i32));
                }
                0x40 => {
                    let _mem_idx = read_leb_u32_at(code, &mut pc)?;
                    let delta = pop_val(&mut stack)?.as_i32()?;
                    let cur_pages = (self.memory.len() / PAGE_SIZE) as u32;
                    if delta < 0 || cur_pages.saturating_add(delta as u32) > self.module.max_pages {
                        stack.push(Val::I32(-1));
                    } else {
                        let new_len = ((cur_pages + delta as u32) as usize) * PAGE_SIZE;
                        self.memory.resize(new_len, 0);
                        stack.push(Val::I32(cur_pages as i32));
                    }
                }
                0x41 => stack.push(Val::I32(read_leb_i32_at(code, &mut pc)?)),
                0x42 => stack.push(Val::I64(read_leb_i64_at(code, &mut pc)?)),
                // i32 comparisons
                0x45 => {
                    let a = pop_val(&mut stack)?.as_i32()?;
                    stack.push(Val::I32(i32::from(a == 0)));
                }
                0x46..=0x4f => {
                    let b = pop_val(&mut stack)?.as_i32()?;
                    let a = pop_val(&mut stack)?.as_i32()?;
                    let cond = match op {
                        0x46 => a == b,
                        0x47 => a != b,
                        0x48 => a < b,
                        0x49 => (a as u32) < (b as u32),
                        0x4a => a > b,
                        0x4b => (a as u32) > (b as u32),
                        0x4c => a <= b,
                        0x4d => (a as u32) <= (b as u32),
                        0x4e => a >= b,
                        _ => (a as u32) >= (b as u32),
                    };
                    stack.push(Val::I32(i32::from(cond)));
                }
                // i64 comparisons
                0x50 => {
                    let a = pop_val(&mut stack)?.as_i64()?;
                    stack.push(Val::I32(i32::from(a == 0)));
                }
                0x51..=0x5a => {
                    let b = pop_val(&mut stack)?.as_i64()?;
                    let a = pop_val(&mut stack)?.as_i64()?;
                    let cond = match op {
                        0x51 => a == b,
                        0x52 => a != b,
                        0x53 => a < b,
                        0x54 => (a as u64) < (b as u64),
                        0x55 => a > b,
                        0x56 => (a as u64) > (b as u64),
                        0x57 => a <= b,
                        0x58 => (a as u64) <= (b as u64),
                        0x59 => a >= b,
                        _ => (a as u64) >= (b as u64),
                    };
                    stack.push(Val::I32(i32::from(cond)));
                }
                // i32 arithmetic & bitwise
                0x6a..=0x78 => {
                    let b = pop_val(&mut stack)?.as_i32()?;
                    let a = pop_val(&mut stack)?.as_i32()?;
                    let out = match op {
                        0x6a => a.wrapping_add(b),
                        0x6b => a.wrapping_sub(b),
                        0x6c => a.wrapping_mul(b),
                        0x6d => {
                            if b == 0 {
                                return Err(WasmTrap::new("division_by_zero", "i32 除零"));
                            }
                            if a == i32::MIN && b == -1 {
                                return Err(WasmTrap::new("integer_overflow", "i32 除法溢出"));
                            }
                            a.wrapping_div(b)
                        }
                        0x6e => {
                            if b == 0 {
                                return Err(WasmTrap::new("division_by_zero", "u32 除零"));
                            }
                            ((a as u32) / (b as u32)) as i32
                        }
                        0x6f => {
                            if b == 0 {
                                return Err(WasmTrap::new("division_by_zero", "i32 取余除零"));
                            }
                            if a == i32::MIN && b == -1 {
                                0
                            } else {
                                a.wrapping_rem(b)
                            }
                        }
                        0x70 => {
                            if b == 0 {
                                return Err(WasmTrap::new("division_by_zero", "u32 取余除零"));
                            }
                            ((a as u32) % (b as u32)) as i32
                        }
                        0x71 => a & b,
                        0x72 => a | b,
                        0x73 => a ^ b,
                        0x74 => a.wrapping_shl(b as u32),
                        0x75 => a.wrapping_shr(b as u32),
                        0x76 => ((a as u32).wrapping_shr(b as u32)) as i32,
                        0x77 => (a as u32).rotate_left(b as u32) as i32,
                        _ => (a as u32).rotate_right(b as u32) as i32,
                    };
                    stack.push(Val::I32(out));
                }
                // i64 arithmetic & bitwise
                0x7c..=0x88 => {
                    let b = pop_val(&mut stack)?.as_i64()?;
                    let a = pop_val(&mut stack)?.as_i64()?;
                    let out = match op {
                        0x7c => a.wrapping_add(b),
                        0x7d => a.wrapping_sub(b),
                        0x7e => a.wrapping_mul(b),
                        0x7f => {
                            if b == 0 {
                                return Err(WasmTrap::new("division_by_zero", "i64 除零"));
                            }
                            if a == i64::MIN && b == -1 {
                                return Err(WasmTrap::new("integer_overflow", "i64 除法溢出"));
                            }
                            a.wrapping_div(b)
                        }
                        0x80 => {
                            if b == 0 {
                                return Err(WasmTrap::new("division_by_zero", "u64 除零"));
                            }
                            ((a as u64) / (b as u64)) as i64
                        }
                        0x81 => {
                            if b == 0 {
                                return Err(WasmTrap::new("division_by_zero", "i64 取余除零"));
                            }
                            if a == i64::MIN && b == -1 {
                                0
                            } else {
                                a.wrapping_rem(b)
                            }
                        }
                        0x82 => {
                            if b == 0 {
                                return Err(WasmTrap::new("division_by_zero", "u64 取余除零"));
                            }
                            ((a as u64) % (b as u64)) as i64
                        }
                        0x83 => a & b,
                        0x84 => a | b,
                        0x85 => a ^ b,
                        0x86 => a.wrapping_shl(b as u32),
                        0x87 => a.wrapping_shr(b as u32),
                        _ => ((a as u64).wrapping_shr(b as u32)) as i64,
                    };
                    stack.push(Val::I64(out));
                }
                0xa7 => {
                    let v = pop_val(&mut stack)?.as_i64()?;
                    stack.push(Val::I32(v as i32));
                }
                0xac => {
                    let v = pop_val(&mut stack)?.as_i32()?;
                    stack.push(Val::I64(v as i64));
                }
                0xad => {
                    let v = pop_val(&mut stack)?.as_i32()?;
                    stack.push(Val::I64((v as u32) as i64));
                }
                other => {
                    return Err(WasmTrap::new(
                        "unsupported_opcode",
                        format!("不支持的 WASM 指令 0x{:02x}", other),
                    ));
                }
            }
        }

        if func_arity == 0 {
            Ok(Vec::new())
        } else {
            let v = pop_val(&mut stack)?;
            Ok(vec![v])
        }
    }
}

fn pop_val(stack: &mut Vec<Val>) -> Result<Val, WasmTrap> {
    stack
        .pop()
        .ok_or_else(|| WasmTrap::new("invalid_wasm", "操作数栈下溢"))
}

fn read_leb_u32_at(code: &[u8], pc: &mut usize) -> Result<u32, WasmTrap> {
    let mut r = ByteReader {
        data: code,
        pos: *pc,
    };
    let v = r.read_u32_leb()?;
    *pc = r.pos;
    Ok(v)
}

fn read_leb_i32_at(code: &[u8], pc: &mut usize) -> Result<i32, WasmTrap> {
    let mut r = ByteReader {
        data: code,
        pos: *pc,
    };
    let v = r.read_i32_leb()?;
    *pc = r.pos;
    Ok(v)
}

fn read_leb_i64_at(code: &[u8], pc: &mut usize) -> Result<i64, WasmTrap> {
    let mut r = ByteReader {
        data: code,
        pos: *pc,
    };
    let v = r.read_i64_leb()?;
    *pc = r.pos;
    Ok(v)
}

/// Linear scan over function bytecode to match `block`/`loop`/`if` with their `else` and `end`.
fn precompute_control_targets(
    code: &[u8],
) -> Result<(BTreeMap<usize, usize>, BTreeMap<usize, usize>), WasmTrap> {
    let mut end_map = BTreeMap::new();
    let mut else_map = BTreeMap::new();
    let mut stack: Vec<usize> = Vec::new();
    let mut pc = 0usize;
    while pc < code.len() {
        let op_pc = pc;
        let op = code[pc];
        pc += 1;
        match op {
            0x02 | 0x03 | 0x04 => {
                if pc >= code.len() {
                    return Err(WasmTrap::new("invalid_wasm", "block 截断"));
                }
                pc += 1; // blocktype
                stack.push(op_pc);
            }
            0x05 => {
                if let Some(&open_pc) = stack.last() {
                    else_map.insert(open_pc, op_pc);
                }
            }
            0x0b => {
                if let Some(open_pc) = stack.pop() {
                    end_map.insert(open_pc, op_pc);
                }
            }
            0x0c | 0x0d | 0x10 | 0x20 | 0x21 | 0x22 | 0x23 | 0x24 | 0x3f | 0x40 => {
                let _ = read_leb_u32_at(code, &mut pc)?;
            }
            0x28 | 0x29 | 0x2c | 0x2d | 0x2e | 0x2f | 0x36 | 0x37 | 0x3a | 0x3b => {
                let _ = read_leb_u32_at(code, &mut pc)?;
                let _ = read_leb_u32_at(code, &mut pc)?;
            }
            0x41 => {
                let _ = read_leb_i32_at(code, &mut pc)?;
            }
            0x42 => {
                let _ = read_leb_i64_at(code, &mut pc)?;
            }
            _ => {}
        }
    }
    if !stack.is_empty() {
        return Err(WasmTrap::new("invalid_wasm", "存在未闭合的 block/loop/if"));
    }
    Ok((end_map, else_map))
}

pub fn run_wasm_inspect_command(path: &Path) -> Result<JsonValue, WasmTrap> {
    if !path.is_file() {
        return Err(WasmTrap::new("not_found", "WASM 文件不存在"));
    }
    let bytes = fs::read(path).map_err(|_| WasmTrap::new("io_error", "无法读取 WASM 文件"))?;
    let mod_sha = sha256_hex(&bytes);
    let module = decode_module(&bytes)?;
    let exports: Vec<JsonValue> = module.func_exports.keys().map(json_str).collect();
    let mut out = BTreeMap::new();
    out.insert("ok".to_string(), json_bool(true));
    out.insert("engine".to_string(), json_str("rust_bandi_edge_wasm"));
    out.insert("module_sha256".to_string(), json_str(mod_sha));
    out.insert("bytes".to_string(), json_u64(bytes.len() as u64));
    out.insert("zero_imports".to_string(), json_bool(true));
    out.insert("initial_pages".to_string(), json_u64(module.initial_pages as u64));
    out.insert("max_pages".to_string(), json_u64(module.max_pages as u64));
    out.insert("has_memory_export".to_string(), json_bool(module.has_memory_export));
    out.insert("exported_functions".to_string(), JsonValue::Array(exports));
    Ok(JsonValue::Object(out))
}

pub fn run_wasm_exec_command(
    path: &Path,
    func_name: &str,
    raw_args: &[i64],
    input_bytes: Option<&[u8]>,
    fuel_limit: u64,
) -> Result<JsonValue, WasmTrap> {
    if !path.is_file() {
        return Err(WasmTrap::new("not_found", "WASM 文件不存在"));
    }
    let bytes = fs::read(path).map_err(|_| WasmTrap::new("io_error", "无法读取 WASM 文件"))?;
    let mod_sha = sha256_hex(&bytes);
    let module = decode_module(&bytes)?;
    let func_idx = *module
        .func_exports
        .get(func_name)
        .ok_or_else(|| WasmTrap::new("func_not_found", format!("导出函数不存在：{}", func_name)))?;
    let ftype = &module.types[module.func_type_indices[func_idx]];
    let capped_fuel = fuel_limit.clamp(1, MAX_FUEL_LIMIT);

    let mut vm = SandboxVm::new(&module, capped_fuel)?;
    let call_args: Vec<Val> = if let Some(payload) = input_bytes {
        if !module.has_memory_export {
            return Err(WasmTrap::new("invalid_wasm", "传入 --input-file 需要模块导出 memory"));
        }
        let end = INPUT_BUFFER_OFFSET
            .checked_add(payload.len())
            .ok_or_else(|| WasmTrap::new("memory_out_of_bounds", "输入载荷溢出"))?;
        if end > vm.memory.len() {
            return Err(WasmTrap::new(
                "memory_out_of_bounds",
                "输入载荷超过 WASM 线性内存容量",
            ));
        }
        vm.memory[INPUT_BUFFER_OFFSET..end].copy_from_slice(payload);
        vec![Val::I32(INPUT_BUFFER_OFFSET as i32), Val::I32(payload.len() as i32)]
    } else {
        if raw_args.len() != ftype.params.len() {
            return Err(WasmTrap::new(
                "invalid_args",
                format!("参数个数不匹配：需要 {}，收到 {}", ftype.params.len(), raw_args.len()),
            ));
        }
        ftype
            .params
            .iter()
            .zip(raw_args.iter())
            .map(|(vt, &n)| match vt {
                ValType::I32 => Val::I32(n as i32),
                ValType::I64 => Val::I64(n),
            })
            .collect()
    };

    let results = vm.call_func(func_idx, &call_args)?;
    let fuel_consumed = capped_fuel - vm.fuel_remaining;

    let mut guards = BTreeMap::new();
    guards.insert("zero_imports".to_string(), json_bool(true));
    guards.insert("zero_fs".to_string(), json_bool(true));
    guards.insert("zero_network".to_string(), json_bool(true));
    guards.insert("fuel_metered".to_string(), json_bool(true));

    let mut out = BTreeMap::new();
    out.insert("ok".to_string(), json_bool(true));
    out.insert("engine".to_string(), json_str("rust_bandi_edge_wasm"));
    out.insert("module_sha256".to_string(), json_str(mod_sha));
    out.insert("func".to_string(), json_str(func_name));
    out.insert(
        "results".to_string(),
        JsonValue::Array(results.into_iter().map(Val::to_json).collect()),
    );
    out.insert("fuel_consumed".to_string(), json_u64(fuel_consumed));
    out.insert("fuel_limit".to_string(), json_u64(capped_fuel));
    out.insert("memory_bytes".to_string(), json_u64(vm.memory.len() as u64));
    out.insert("sandbox_guarantees".to_string(), JsonValue::Object(guards));
    Ok(JsonValue::Object(out))
}

#[cfg(test)]
mod tests {
    use super::*;

    fn push_section(out: &mut Vec<u8>, id: u8, payload: &[u8]) {
        out.push(id);
        out.push(payload.len() as u8);
        out.extend_from_slice(payload);
    }

    /// Build a minimal valid WASM module: `(func (export "add") (param i32 i32) (result i32) local.get 0 local.get 1 i32.add)`
    fn wasm_add_module() -> Vec<u8> {
        let mut m = b"\0asm\x01\0\0\0".to_vec();
        // Type: 1 func (i32, i32) -> (i32)
        push_section(&mut m, 1, &[1, 0x60, 2, 0x7f, 0x7f, 1, 0x7f]);
        // Func: 1 func -> type 0
        push_section(&mut m, 3, &[1, 0]);
        // Export: "add" -> func 0
        push_section(&mut m, 7, &[1, 3, b'a', b'd', b'd', 0, 0]);
        // Code: 1 body, 0 locals, local.get 0, local.get 1, i32.add, end
        push_section(&mut m, 10, &[1, 7, 0, 0x20, 0, 0x20, 1, 0x6a, 0x0b]);
        m
    }

    /// Build an infinite-loop WASM module: `(func (export "spin") (loop (br 0)))`
    fn wasm_infinite_loop_module() -> Vec<u8> {
        let mut m = b"\0asm\x01\0\0\0".to_vec();
        push_section(&mut m, 1, &[1, 0x60, 0, 0]);
        push_section(&mut m, 3, &[1, 0]);
        push_section(&mut m, 7, &[1, 4, b's', b'p', b'i', b'n', 0, 0]);
        // Code: 0 locals, loop(void), br 0, end, end
        push_section(&mut m, 10, &[1, 7, 0, 0x03, 0x40, 0x0c, 0, 0x0b, 0x0b]);
        m
    }

    /// Build a WASM module attempting to import a host function (must fail closed!)
    fn wasm_with_host_import() -> Vec<u8> {
        let mut m = b"\0asm\x01\0\0\0".to_vec();
        push_section(&mut m, 1, &[1, 0x60, 0, 0]);
        // Import: 1 import from "wasi" "fd_write" func type 0
        push_section(
            &mut m,
            2,
            &[1, 4, b'w', b'a', b's', b'i', 8, b'f', b'd', b'_', b'w', b'r', b'i', b't', b'e', 0, 0],
        );
        m
    }

    /// Build a WASM module that attempts out-of-bounds memory read `(i32.load (i32.const 70000))`
    fn wasm_oob_memory_module() -> Vec<u8> {
        let mut m = b"\0asm\x01\0\0\0".to_vec();
        push_section(&mut m, 1, &[1, 0x60, 0, 1, 0x7f]);
        push_section(&mut m, 3, &[1, 0]);
        push_section(&mut m, 5, &[1, 1, 1, 1]); // 1 page = 65536 bytes
        push_section(&mut m, 7, &[1, 3, b'o', b'o', b'b', 0, 0]);
        // Code: 0 locals, i32.const 70000 (LEB: 0xf0 0xa2 0x04), i32.load align=0 offset=0, end
        push_section(&mut m, 10, &[1, 9, 0, 0x41, 0xf0, 0xa2, 0x04, 0x28, 0, 0, 0x0b]);
        m
    }

    #[test]
    fn executes_pure_add_wasm_module_with_fuel_accounting() {
        let m = decode_module(&wasm_add_module()).unwrap();
        let mut vm = SandboxVm::new(&m, 1000).unwrap();
        let res = vm.call_func(0, &[Val::I32(19), Val::I32(23)]).unwrap();
        assert_eq!(res, vec![Val::I32(42)]);
        assert!(vm.fuel_remaining < 1000);
    }

    #[test]
    fn traps_infinite_loop_on_fuel_exhausted() {
        let m = decode_module(&wasm_infinite_loop_module()).unwrap();
        let mut vm = SandboxVm::new(&m, 50).unwrap();
        let err = vm.call_func(0, &[]).unwrap_err();
        assert_eq!(err.code, "fuel_exhausted");
    }

    #[test]
    fn rejects_any_host_import_fail_closed() {
        let err = decode_module(&wasm_with_host_import()).unwrap_err();
        assert_eq!(err.code, "forbidden_import");
    }

    #[test]
    fn traps_out_of_bounds_memory_access() {
        let m = decode_module(&wasm_oob_memory_module()).unwrap();
        let mut vm = SandboxVm::new(&m, 500).unwrap();
        let err = vm.call_func(0, &[]).unwrap_err();
        assert_eq!(err.code, "memory_out_of_bounds");
    }
}
