// Zstandard 流式解压（读 Codex 的 .jsonl.zst 归档用；macOS 系统库里没有 zstd）。
// 搬自 fzstd（https://github.com/101arrowz/fzstd @ 4527daeb1fd8e5c3cff89262fc0d779593e5f2fd，MIT，Copyright (c) 2020 Arjun Barrett，
// 许可证原文 third_party/fzstd/LICENSE）src/index.ts 的解码部分，逐段对照翻译：rzfh / rfse / rhu / dhu / dhu4 / rzb / Decompress.push，函数名、变量名照原文。
// 改动：越界读按 0（JS 类型数组越界读回 undefined）；数据给出的长度 / 距离越界时报错而不是写飞（坏数据不让 App 崩）；
//   偏移的额外位按 5 字节读（原文读 4 字节，超过 2^25 的距离会算错）；只译流式解压，不要一次性解压和指定输出缓冲那条路。
import Foundation

enum ZstdError: Error { case invalidData, windowTooLarge, invalidBlockType, accuracyTooHigh, distanceTooFarBack, unexpectedEOF }

private typealias Bytes = UnsafeBufferPointer<UInt8>

@inline(__always) private func g(_ d: Bytes, _ i: Int) -> Int { i >= 0 && i < d.count ? Int(d[i]) : 0 }
@inline(__always) private func g2(_ d: Bytes, _ i: Int) -> Int { g(d, i) | g(d, i + 1) << 8 }
@inline(__always) private func g3(_ d: Bytes, _ i: Int) -> Int { g(d, i) | g(d, i + 1) << 8 | g(d, i + 2) << 16 }
@inline(__always) private func g5(_ d: Bytes, _ i: Int) -> Int { g3(d, i) | g(d, i + 3) << 24 | g(d, i + 4) << 32 }
@inline(__always) private func msb(_ v: Int) -> Int { v <= 0 ? -1 : Int.bitWidth - 1 - v.leadingZeroBitCount }

/// Huffman decoding table
private struct HDT { var b: Int; var s: [UInt8]; var n: [UInt8] }
/// FSE decoding table
private struct FSEDT { var b: Int; var s: [UInt8]; var n: [UInt8]; var t: [UInt16] }

/// decompress Zstandard state
private final class DZstdState {
    var b: Int  // byte
    var w: [UInt8]  // window
    let e: Int  // window size
    let m: Int  // max block size
    let c: Int  // has checksum
    var o: [Int] = [1, 4, 8]  // offsets
    var h: HDT?  // last huffman decoding table
    var t: [FSEDT]?  // last FSE decoding tables
    var l = 0  // last block
    init(b: Int, ws: Int, c: Int) { self.b = b; w = [UInt8](repeating: 0, count: ws); e = ws; m = min(131072, ws); self.c = c }
}

private enum Header { case frame(DZstdState), skip(Int) }

private let maxWindow = 1 << 28

/// read Zstandard frame header
private func rzfh(_ dat: Bytes) throws -> Header {
    let n3 = g3(dat, 0)
    if n3 == 0x2FB528 && g(dat, 3) == 253 {
        let flg = g(dat, 4)
        //  single segment       checksum             dict flag     frame content flag
        let ss = (flg >> 5) & 1, cc = (flg >> 2) & 1, df = flg & 3, fcf = flg >> 6
        if flg & 8 != 0 { throw ZstdError.invalidData }
        var bt = 6 - ss
        bt += df == 3 ? 4 : df  // dictionary id（不支持字典，跳过）
        let fsb = fcf != 0 ? (1 << fcf) : ss
        var fss = 0
        for i in 0..<fsb { fss |= g(dat, bt + i) << (i << 3) }
        if fcf == 1 { fss += 256 }
        var ws = fss
        if ss == 0 {
            let wb = 1 << (10 + (g(dat, 5) >> 3))
            ws = wb + (wb >> 3) * (g(dat, 5) & 7)
        }
        if ws > maxWindow || ws < 0 { throw ZstdError.windowTooLarge }
        return .frame(DZstdState(b: bt + fsb, ws: ws, c: cc))
    } else if ((n3 >> 4) | (g(dat, 3) << 20)) == 0x184D2A5 {
        return .skip((g2(dat, 4) | g2(dat, 6) << 16) + 8)  // skippable
    }
    throw ZstdError.invalidData
}

/// read finite state entropy
private func rfse(_ dat: Bytes, _ bt: Int, _ mal: Int) throws -> (Int, FSEDT) {
    var tpos = (bt << 3) + 4
    let al = (g(dat, bt) & 15) + 5
    if al > mal { throw ZstdError.accuracyTooHigh }
    let sz = 1 << al
    //  probabilities symbols  repeat   high threshold
    var probs = sz, sym = -1, re = -1, ht = sz
    var freq = [Int](repeating: 0, count: 256)
    var syms = [UInt8](repeating: 0, count: sz), nbits = [UInt8](repeating: 0, count: sz), nstate = [UInt16](repeating: 0, count: sz)
    while sym < 255 && probs > 0 {
        let bits = msb(probs + 1)
        let cbt = tpos >> 3
        let msk = (1 << (bits + 1)) - 1
        var val = (g3(dat, cbt) >> (tpos & 7)) & msk
        let msk1fb = (1 << bits) - 1
        let msv = msk - probs - 1  // max small value
        let sval = val & msk1fb
        if sval < msv { tpos += bits; val = sval } else {
            tpos += bits + 1
            if val > msk1fb { val -= msv }
        }
        sym += 1; val -= 1; freq[sym] = val
        if val == -1 {
            probs += val
            ht -= 1; syms[ht] = UInt8(sym)
        } else { probs -= val }
        if val == 0 {
            repeat {
                let rbt = tpos >> 3
                re = (g2(dat, rbt) >> (tpos & 7)) & 3
                tpos += 2
                sym += re
            } while re == 3
        }
    }
    if sym > 255 || probs != 0 { throw ZstdError.invalidData }
    var sympos = 0
    let sstep = (sz >> 1) + (sz >> 3) + 3, smask = sz - 1  // sym step (coprime with sz - formula from zstd source)
    var dstate = [Int](repeating: 0, count: 256)  // 原文和 freq 共用一块内存：出现过的符号初值是 freq，「小于 1」的是 1
    for s in 0...max(sym, 0) {
        let sf = freq[s]
        if sf < 1 { dstate[s] = -sf; continue }
        dstate[s] = sf
        for _ in 0..<sf {
            syms[sympos] = UInt8(s)
            repeat { sympos = (sympos + sstep) & smask } while sympos >= ht
        }
    }
    if sympos != 0 { throw ZstdError.invalidData }  // After spreading symbols, should be zero again
    for i in 0..<sz {
        let ns = dstate[Int(syms[i])]  // next state
        dstate[Int(syms[i])] += 1
        let nb = al - msb(ns)
        nbits[i] = UInt8(truncatingIfNeeded: nb)
        nstate[i] = UInt16(truncatingIfNeeded: (ns << nb) - sz)
    }
    return ((tpos + 7) >> 3, FSEDT(b: al, s: syms, n: nbits, t: nstate))
}

/// read huffman
private func rhu(_ dat: Bytes, _ bt0: Int) throws -> (Int, HDT) {
    var bt = bt0, wc = -1
    let hb = g(dat, bt)
    var hw = [Int](repeating: 0, count: 256), rc = [Int](repeating: 0, count: 16), ri = [Int](repeating: 0, count: 16)
    // NOTE: at this point bt is 1 less than expected
    if hb < 128 {
        let (ebt, fdt) = try rfse(dat, bt + 1, 6)
        bt += hb
        let epos = ebt << 3
        let lb = g(dat, bt)
        if lb == 0 { throw ZstdError.invalidData }
        var st1 = 0, st2 = 0, btr1 = fdt.b, btr2 = btr1
        bt += 1
        var fpos = (bt << 3) - 8 + msb(lb)  // pre-increment to account for original deficit of 1
        while true {
            fpos -= btr1
            if fpos < epos { break }
            var cbt = fpos >> 3
            st1 += (g2(dat, cbt) >> (fpos & 7)) & ((1 << btr1) - 1)
            wc += 1; if wc > 255 { throw ZstdError.invalidData }
            hw[wc] = Int(fdt.s[st1])
            fpos -= btr2
            if fpos < epos { break }
            cbt = fpos >> 3
            st2 += (g2(dat, cbt) >> (fpos & 7)) & ((1 << btr2) - 1)
            wc += 1; if wc > 255 { throw ZstdError.invalidData }
            hw[wc] = Int(fdt.s[st2])
            btr1 = Int(fdt.n[st1]); st1 = Int(fdt.t[st1])
            btr2 = Int(fdt.n[st2]); st2 = Int(fdt.t[st2])
        }
        wc += 1
        if wc > 255 { throw ZstdError.invalidData }
    } else {
        wc = hb - 127
        var i = 0
        while i < wc {
            bt += 1
            let byte = g(dat, bt)
            hw[i] = byte >> 4
            hw[i + 1] = byte & 15
            i += 2
        }
        bt += 1
    }
    var wes = 0  // weight exponential sum
    for i in 0..<wc {
        let wt = hw[i]
        if wt > 11 { throw ZstdError.invalidData }  // bits must be at most 11, same as weight
        if wt != 0 { wes += 1 << (wt - 1) }
    }
    let mb = msb(wes) + 1  // max bits
    if mb < 1 || mb > 11 { throw ZstdError.invalidData }
    let ts = 1 << mb  // table size
    let rem = ts - wes  // remaining sum
    if rem & (rem - 1) != 0 { throw ZstdError.invalidData }  // must be power of 2
    hw[wc] = msb(rem) + 1; wc += 1
    for i in 0..<wc {
        let wt = hw[i]
        if wt > mb + 1 { throw ZstdError.invalidData }
        hw[i] = wt != 0 ? mb + 1 - wt : 0
        rc[hw[i]] += 1
    }
    var syms = [UInt8](repeating: 0, count: ts), nb = [UInt8](repeating: 0, count: ts)
    ri[mb] = 0
    var i = mb
    while i > 0 {
        let pv = ri[i], end = pv + rc[i] * (1 << (mb - i))
        if end > ts { throw ZstdError.invalidData }
        ri[i - 1] = end
        for k in pv..<end { nb[k] = UInt8(i) }
        i -= 1
    }
    if ri[0] != ts { throw ZstdError.invalidData }
    for i in 0..<wc {
        let bits = hw[i]
        if bits != 0 {
            let code = ri[bits], end = code + (1 << (mb - bits))
            if end > ts { throw ZstdError.invalidData }
            for k in code..<end { syms[k] = UInt8(i) }
            ri[bits] = end
        }
    }
    return (bt, HDT(b: mb, s: syms, n: nb))
}

// Tables generated using this: https://gist.github.com/101arrowz/a979452d4355992cbf8f257cbffc9edd
private let dllt: FSEDT = defaultTable([81, 16, 99, 140, 49, 198, 24, 99, 12, 33, 196, 24, 99, 102, 102, 134, 70, 146, 4], 6)  // default literal length table
private let dmlt: FSEDT = defaultTable([33, 20, 196, 24, 99, 140, 33, 132, 16, 66, 8, 33, 132, 16, 66, 8, 33, 68, 68, 68, 68, 68, 68, 68, 68, 36, 9], 6)  // default match length table
private let doct: FSEDT = defaultTable([32, 132, 16, 66, 102, 70, 68, 68, 68, 68, 36, 73, 2], 5)  // default offset code table

private func defaultTable(_ b: [UInt8], _ mal: Int) -> FSEDT {
    b.withUnsafeBufferPointer { p in try! rfse(p, 0, mal).1 }
}

/// bits to baseline
private func b2bl(_ b: [Int], _ s0: Int) -> [Int] {
    var s = s0
    return b.map { x in defer { s += 1 << x }; return s }
}

private let llb = [0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1, 1, 1, 1, 2, 2, 3, 3, 4, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16]  // literal length bits
private let llbl = b2bl(llb, 0)  // literal length baseline
private let mlb = [0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0,
                   1, 1, 1, 1, 2, 2, 3, 3, 4, 4, 5, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16]  // match length bits
private let mlbl = b2bl(mlb, 3)  // match length baseline

/// decode huffman stream（dat 是这一条流；写进 out[os ..< os + ss]）
private func dhu(_ dat: Bytes, _ out: inout [UInt8], _ os: Int, _ ss: Int, _ hu: HDT) throws {
    let len = dat.count
    let lb = g(dat, len - 1), msk = (1 << hu.b) - 1, eb = -hu.b
    if lb == 0 { throw ZstdError.invalidData }
    var st = 0, btr = hu.b, pos = (len << 3) - 8 + msb(lb) - btr, i = -1
    while pos > eb && i < ss {
        let cbt = pos >> 3
        let val = g3(dat, cbt) >> (pos & 7)
        st = ((st << btr) | val) & msk
        i += 1
        if i >= ss { throw ZstdError.invalidData }
        out[os + i] = hu.s[st]
        btr = Int(hu.n[st])
        pos -= btr
    }
    if pos != eb || i + 1 != ss { throw ZstdError.invalidData }
}

/// decode huffman stream 4x
private func dhu4(_ dat: Bytes, _ out: inout [UInt8], _ os: Int, _ ss: Int, _ hu: HDT) throws {
    let sz1 = (ss + 3) >> 2, sz2 = sz1 << 1, sz3 = sz1 + sz2
    let l1 = g2(dat, 0), l2 = g2(dat, 2), l3 = g2(dat, 4)
    let a = 6, b = a + l1, c = b + l2, d = c + l3
    if d > dat.count { throw ZstdError.invalidData }
    let cut = { (x: Int, y: Int) in Bytes(rebasing: dat[x..<y]) }
    let span = { (x: Int, y: Int) in (min(x, ss), max(0, min(y, ss) - min(x, ss))) }  // 同 JS subarray 的截取
    var r = span(0, sz1); try dhu(cut(a, b), &out, os + r.0, r.1, hu)
    r = span(sz1, sz2); try dhu(cut(b, c), &out, os + r.0, r.1, hu)
    r = span(sz2, sz3); try dhu(cut(c, d), &out, os + r.0, r.1, hu)
    r = span(sz3, ss); try dhu(cut(d, dat.count), &out, os + r.0, r.1, hu)
}

/// read Zstandard block：块不完整回 nil
private func rzb(_ dat: Bytes, _ st: DZstdState) throws -> [UInt8]? {
    var bt = st.b
    let b0 = g(dat, bt), btype = (b0 >> 1) & 3
    st.l = b0 & 1
    let sz = (b0 >> 3) | (g(dat, bt + 1) << 5) | (g(dat, bt + 2) << 13)
    bt += 3
    let ebt = bt + sz  // end byte for block
    if btype == 1 {
        if bt >= dat.count { return nil }
        if sz > max(st.m, 1) { throw ZstdError.invalidData }
        st.b = bt + 1
        return [UInt8](repeating: dat[bt], count: sz)
    }
    if ebt > dat.count { return nil }
    if btype == 0 {
        if sz > max(st.m, 1) { throw ZstdError.invalidData }
        st.b = ebt
        return Array(dat[bt..<ebt])
    }
    if btype == 2 {
        //  byte 3        lit btype     size format
        let b3 = g(dat, bt), lbt = b3 & 3, sf = (b3 >> 2) & 3
        var lss = b3 >> 4, lcs = 0, s4 = 0  // lit src size  lit cmp sz 4 streams
        if lbt < 2 {
            if sf & 1 != 0 {
                bt += 1; lss |= g(dat, bt) << 4
                if sf & 2 != 0 { bt += 1; lss |= g(dat, bt) << 12 }
            } else { lss = b3 >> 3 }
        } else {
            s4 = sf
            if sf < 2 {
                bt += 1; lss |= (g(dat, bt) & 63) << 4; lcs = g(dat, bt) >> 6
                bt += 1; lcs |= g(dat, bt) << 2
            } else if sf == 2 {
                bt += 1; lss |= g(dat, bt) << 4
                bt += 1; lss |= (g(dat, bt) & 3) << 12; lcs = g(dat, bt) >> 2
                bt += 1; lcs |= g(dat, bt) << 6
            } else {
                bt += 1; lss |= g(dat, bt) << 4
                bt += 1; lss |= (g(dat, bt) & 63) << 12; lcs = g(dat, bt) >> 6
                bt += 1; lcs |= g(dat, bt) << 2
                bt += 1; lcs |= g(dat, bt) << 10
            }
        }
        bt += 1
        let m = st.m
        if lss > m { throw ZstdError.invalidData }
        // add literals to end - can never overlap with backreferences because unused literals always appended
        var buf = [UInt8](repeating: 0, count: m)
        var spl = m - lss  // starting point for literals
        if lbt == 0 {
            if bt + lss > dat.count { throw ZstdError.invalidData }
            for i in 0..<lss { buf[spl + i] = dat[bt + i] }
            bt += lss
        } else if lbt == 1 {
            let v = UInt8(g(dat, bt)); bt += 1
            for i in spl..<m { buf[i] = v }
        } else {
            var hu = st.h  // huffman table
            if lbt == 2 {
                let (nbt, h) = try rhu(dat, bt)
                lcs -= nbt - bt  // subtract description length
                bt = nbt
                st.h = h; hu = h
            }
            guard let hu, lcs >= 0, bt + lcs <= dat.count else { throw ZstdError.invalidData }
            let sub = Bytes(rebasing: dat[bt..<(bt + lcs)])
            if s4 != 0 { try dhu4(sub, &buf, spl, lss, hu) } else { try dhu(sub, &buf, spl, lss, hu) }
            bt += lcs
        }
        var ns = g(dat, bt); bt += 1  // num sequences
        if ns != 0 {
            if ns == 255 { ns = g2(dat, bt) + 0x7F00; bt += 2 }
            else if ns > 127 { ns = ((ns - 128) << 8) | g(dat, bt); bt += 1 }
            let scm = g(dat, bt); bt += 1  // symbol compression modes
            if scm & 3 != 0 { throw ZstdError.invalidData }
            var dts = [dmlt, doct, dllt]
            for i in stride(from: 2, through: 0, by: -1) {
                let md = (scm >> ((i << 1) + 2)) & 3
                if md == 1 {
                    dts[i] = FSEDT(b: 0, s: [UInt8(g(dat, bt))], n: [0], t: [0])  // rle
                    bt += 1
                } else if md == 2 {
                    let (nbt, t) = try rfse(dat, bt, 9 - (i & 1))  // accuracy log 8 for offsets, 9 for others
                    bt = nbt; dts[i] = t
                } else if md == 3 {
                    guard let t = st.t else { throw ZstdError.invalidData }
                    dts[i] = t[i]
                }
            }
            st.t = dts
            let mlt = dts[0], oct = dts[1], llt = dts[2]
            let lb = g(dat, ebt - 1)
            if lb == 0 { throw ZstdError.invalidData }
            var spos = (ebt << 3) - 8 + msb(lb) - llt.b, cbt = spos >> 3, oubt = 0
            var lst = (g2(dat, cbt) >> (spos & 7)) & ((1 << llt.b) - 1)
            spos -= oct.b; cbt = spos >> 3
            var ost = (g2(dat, cbt) >> (spos & 7)) & ((1 << oct.b) - 1)
            spos -= mlt.b; cbt = spos >> 3
            var mst = (g2(dat, cbt) >> (spos & 7)) & ((1 << mlt.b) - 1)
            for _ in 0..<ns {
                let llc = Int(llt.s[lst]), lbtr = Int(llt.n[lst])
                let mlc = Int(mlt.s[mst]), mbtr = Int(mlt.n[mst])
                let ofc = Int(oct.s[ost]), obtr = Int(oct.n[ost])
                if llc >= llb.count || mlc >= mlb.count || ofc > 31 { throw ZstdError.invalidData }

                spos -= ofc; cbt = spos >> 3
                let ofp = 1 << ofc
                var off = ofp + ((g5(dat, cbt) >> (spos & 7)) & (ofp - 1))
                spos -= mlb[mlc]; cbt = spos >> 3
                var ml = mlbl[mlc] + ((g3(dat, cbt) >> (spos & 7)) & ((1 << mlb[mlc]) - 1))
                spos -= llb[llc]; cbt = spos >> 3
                let ll = llbl[llc] + ((g3(dat, cbt) >> (spos & 7)) & ((1 << llb[llc]) - 1))

                spos -= lbtr; cbt = spos >> 3
                lst = Int(llt.t[lst]) + ((g2(dat, cbt) >> (spos & 7)) & ((1 << lbtr) - 1))
                spos -= mbtr; cbt = spos >> 3
                mst = Int(mlt.t[mst]) + ((g2(dat, cbt) >> (spos & 7)) & ((1 << mbtr) - 1))
                spos -= obtr; cbt = spos >> 3
                ost = Int(oct.t[ost]) + ((g2(dat, cbt) >> (spos & 7)) & ((1 << obtr) - 1))

                if off > 3 {
                    st.o[2] = st.o[1]
                    st.o[1] = st.o[0]
                    off -= 3
                    st.o[0] = off
                } else {
                    let idx = off - (ll != 0 ? 1 : 0)
                    if idx != 0 {
                        off = idx == 3 ? st.o[0] - 1 : st.o[idx]
                        if idx > 1 { st.o[2] = st.o[1] }
                        st.o[1] = st.o[0]
                        st.o[0] = off
                    } else { off = st.o[0] }
                }
                if spl + ll > m || off <= 0 { throw ZstdError.invalidData }
                for i in 0..<ll { buf[oubt + i] = buf[spl + i] }
                oubt += ll; spl += ll
                var stin = oubt - off
                if stin < 0 {
                    var len = -stin
                    let bs = st.e + stin
                    if bs < 0 { throw ZstdError.distanceTooFarBack }
                    if len > ml { len = ml }
                    if oubt + len > m { throw ZstdError.invalidData }
                    for i in 0..<len { buf[oubt + i] = st.w[bs + i] }
                    oubt += len; ml -= len; stin = 0
                }
                if oubt + ml > m { throw ZstdError.invalidData }
                for i in 0..<ml { buf[oubt + i] = buf[stin + i] }
                oubt += ml
            }
            if oubt != spl {
                while spl < m { buf[oubt] = buf[spl]; oubt += 1; spl += 1 }
            } else { oubt = m }
            buf.removeSubrange(oubt...)
        } else if spl != 0 {
            buf.removeSubrange(..<spl)
        }
        st.b = ebt
        return buf
    }
    throw ZstdError.invalidBlockType
}

/// Decompressor for Zstandard streamed data（原文 class Decompress）：push 一块块压缩数据，解出的数据交给 ondata
final class ZstdStream {
    private enum S { case header, skip(Int), frame(DZstdState) }
    private var s: S = .header
    private var c: [UInt8] = []  // 不够解一块时攒着的输入（原文 c / l）
    private var z = 0

    func push(_ input: [UInt8], final: Bool, _ ondata: ([UInt8]) throws -> Void) throws {
        var chunk = input
        if case .skip(let n) = s {
            let sub = min(chunk.count, n)
            chunk.removeSubrange(..<sub)
            s = n - sub > 0 ? .skip(n - sub) : .header
        }
        let ncs = chunk.count + c.count
        if case .header = s {
            if final {
                if ncs == 0 { return }
                if ncs < 5 { throw ZstdError.unexpectedEOF }  // min for frame + one block
            } else if ncs < 18 {
                c += chunk
                return
            }
            if !c.isEmpty { chunk = c + chunk; c = [] }
            switch try chunk.withUnsafeBufferPointer(rzfh) {
            case .skip(let n): s = .skip(n); return try push(chunk, final: final, ondata)
            case .frame(let st): s = .frame(st)
            }
        }
        guard case .frame(let st) = s else {
            if final { throw ZstdError.unexpectedEOF }
            return
        }
        if ncs < (z != 0 ? z : 3) {
            if final { throw ZstdError.unexpectedEOF }
            c += chunk
            return
        }
        if !c.isEmpty { chunk = c + chunk; c = [] }
        if z == 0 {
            let b0 = chunk.withUnsafeBufferPointer { g($0, st.b) }, b1 = chunk.withUnsafeBufferPointer { g($0, st.b + 1) }, b2 = chunk.withUnsafeBufferPointer { g($0, st.b + 2) }
            z = (b0 & 2) != 0 ? 4 : 3 + ((b0 >> 3) | (b1 << 5) | (b2 << 13))
            if ncs < z {
                if final { throw ZstdError.unexpectedEOF }
                c = chunk
                return
            }
        }
        z = 0
        while true {
            guard let blk = try chunk.withUnsafeBufferPointer({ try rzb($0, st) }) else {
                if final { throw ZstdError.unexpectedEOF }
                c = Array(chunk[st.b...])
                st.b = 0
                return
            }
            try ondata(blk)
            let n = min(blk.count, st.w.count)
            if n > 0 {
                st.w.withUnsafeMutableBufferPointer { w in  // 窗口左移 n，新解出的接在末尾（原文 cpw + set）
                    let base = w.baseAddress!
                    memmove(base, base + n, w.count - n)
                    blk.withUnsafeBufferPointer { b in _ = memcpy(base + (w.count - n), b.baseAddress! + (b.count - n), n) }
                }
            }
            if st.l != 0 {
                let rest = Array(chunk[st.b...])
                s = st.c * 4 > 0 ? .skip(st.c * 4) : .header
                return try push(rest, final: final, ondata)
            }
        }
    }
}
