/* Pure-JS ISO/IEC 18004 QR Code SVG Data URI Generator (Versions 1..12, ECC Level L)
 * Zero external network calls — renders crisp scannable QR SVGs offline in <1ms
 * for both 5-second dynamic VeloPass gate tokens and EMVCo Napas247 VietQR payloads.
 */
window.VPQRGen = (() => {
  // Version 1..12 capabilities for ECC Level L: [totalDataCodewords, ecCodewordsPerBlock, numBlocksGroup1, dataCwGroup1, numBlocksGroup2, dataCwGroup2]
  const V_SPEC_L = [
    null,
    [19, 7, 1, 19, 0, 0],     // V1  (21x21)
    [34, 10, 1, 34, 0, 0],    // V2  (25x25)
    [55, 15, 1, 55, 0, 0],    // V3  (29x29)
    [80, 20, 1, 80, 0, 0],    // V4  (33x33)
    [108, 26, 1, 108, 0, 0],  // V5  (37x37)
    [136, 18, 2, 68, 0, 0],   // V6  (41x41)
    [156, 20, 2, 78, 0, 0],   // V7  (45x45)
    [194, 24, 2, 97, 0, 0],   // V8  (49x49)
    [232, 30, 2, 116, 0, 0],  // V9  (53x53)
    [274, 18, 2, 68, 2, 69],  // V10 (57x57)
    [324, 20, 4, 81, 0, 0],   // V11 (61x61)
    [370, 24, 2, 92, 2, 93],  // V12 (65x65)
  ];

  const ALIGN_POS = [
    null,
    [],
    [6, 18],
    [6, 22],
    [6, 26],
    [6, 30],
    [6, 34],
    [6, 22, 38],
    [6, 24, 42],
    [6, 26, 46],
    [6, 28, 50],
    [6, 30, 54],
    [6, 32, 58],
  ];

  // GF(256) tables with primitive polynomial 0x11D
  const GF_EXP = new Uint8Array(512);
  const GF_LOG = new Uint8Array(256);
  (() => {
    let x = 1;
    for (let i = 0; i < 255; i++) {
      GF_EXP[i] = x;
      GF_LOG[x] = i;
      x <<= 1;
      if (x & 0x100) x ^= 0x11d;
    }
    for (let i = 255; i < 512; i++) GF_EXP[i] = GF_EXP[i - 255];
  })();

  function gfMul(a, b) {
    if (a === 0 || b === 0) return 0;
    return GF_EXP[GF_LOG[a] + GF_LOG[b]];
  }

  function rsDivisor(degree) {
    let result = new Uint8Array(degree);
    result[degree - 1] = 1;
    let root = 1;
    for (let i = 0; i < degree; i++) {
      for (let j = 0; j < degree; j++) {
        result[j] = gfMul(result[j], root);
        if (j + 1 < degree) result[j] ^= result[j + 1];
      }
      root = gfMul(root, 0x02);
    }
    return result;
  }

  function rsRemainder(data, divisor) {
    const result = new Uint8Array(divisor.length);
    for (let i = 0; i < data.length; i++) {
      const factor = data[i] ^ result[0];
      result.copyWithin(0, 1);
      result[divisor.length - 1] = 0;
      for (let j = 0; j < divisor.length; j++) {
        result[j] ^= gfMul(divisor[j], factor);
      }
    }
    return result;
  }

  function utf8Bytes(str) {
    return new TextEncoder().encode(String(str));
  }

  function appendBits(val, len, bitArr) {
    for (let i = len - 1; i >= 0; i--) bitArr.push((val >>> i) & 1);
  }

  function getBit(x, i) {
    return ((x >>> i) & 1) !== 0;
  }

  function encodeMatrix(text) {
    const bytes = utf8Bytes(text);
    let ver = 1;
    while (ver <= 12) {
      const charCountBits = ver <= 9 ? 8 : 16;
      const availBits = V_SPEC_L[ver][0] * 8;
      if (4 + charCountBits + bytes.length * 8 <= availBits) break;
      ver++;
    }
    if (ver > 12) throw new Error("QR payload exceeds Version 12 capacity");

    const spec = V_SPEC_L[ver];
    const totalDataCw = spec[0];
    const ecPerBlock = spec[1];
    const g1Blocks = spec[2];
    const g1DataCw = spec[3];
    const g2Blocks = spec[4];
    const g2DataCw = spec[5];

    const bits = [];
    appendBits(0b0100, 4, bits); // Byte mode
    appendBits(bytes.length, ver <= 9 ? 8 : 16, bits);
    for (let i = 0; i < bytes.length; i++) appendBits(bytes[i], 8, bits);

    const capacityBits = totalDataCw * 8;
    appendBits(0, Math.min(4, capacityBits - bits.length), bits);
    appendBits(0, (8 - (bits.length % 8)) % 8, bits);
    for (let pad = 0xec; bits.length < capacityBits; pad ^= 0xec ^ 0x11) {
      appendBits(pad, 8, bits);
    }

    const dataCw = new Uint8Array(totalDataCw);
    for (let i = 0; i < bits.length; i++) {
      dataCw[i >>> 3] |= bits[i] << (7 - (i & 7));
    }

    // Split into blocks & compute Reed-Solomon EC codewords
    const divisor = rsDivisor(ecPerBlock);
    const dataBlocks = [];
    const ecBlocks = [];
    let offset = 0;
    for (let b = 0; b < g1Blocks + g2Blocks; b++) {
      const len = b < g1Blocks ? g1DataCw : g2DataCw;
      const blk = dataCw.slice(offset, offset + len);
      offset += len;
      dataBlocks.push(blk);
      ecBlocks.push(rsRemainder(blk, divisor));
    }

    // Interleave data + EC codewords
    const allCodewords = [];
    const maxDataLen = Math.max(g1DataCw, g2DataCw);
    for (let i = 0; i < maxDataLen; i++) {
      for (let b = 0; b < dataBlocks.length; b++) {
        if (i < dataBlocks[b].length) allCodewords.push(dataBlocks[b][i]);
      }
    }
    for (let i = 0; i < ecPerBlock; i++) {
      for (let b = 0; b < ecBlocks.length; b++) {
        allCodewords.push(ecBlocks[b][i]);
      }
    }

    const size = ver * 4 + 17;
    const modules = Array.from({ length: size }, () => new Uint8Array(size));
    const isFunc = Array.from({ length: size }, () => new Uint8Array(size));

    function setFuncModule(x, y, isDark) {
      modules[y][x] = isDark ? 1 : 0;
      isFunc[y][x] = 1;
    }

    function drawFinderPattern(cx, cy) {
      for (let dy = -4; dy <= 4; dy++) {
        for (let dx = -4; dx <= 4; dx++) {
          const xx = cx + dx;
          const yy = cy + dy;
          if (xx >= 0 && xx < size && yy >= 0 && yy < size) {
            const dist = Math.max(Math.abs(dx), Math.abs(dy));
            setFuncModule(xx, yy, dist !== 2 && dist !== 4);
          }
        }
      }
    }

    function drawAlignmentPattern(cx, cy) {
      for (let dy = -2; dy <= 2; dy++) {
        for (let dx = -2; dx <= 2; dx++) {
          setFuncModule(cx + dx, cy + dy, Math.max(Math.abs(dx), Math.abs(dy)) !== 1);
        }
      }
    }

    // Timing patterns
    for (let i = 0; i < size; i++) {
      setFuncModule(6, i, i % 2 === 0);
      setFuncModule(i, 6, i % 2 === 0);
    }

    // 3 Finder patterns
    drawFinderPattern(3, 3);
    drawFinderPattern(size - 4, 3);
    drawFinderPattern(3, size - 4);

    // Alignment patterns
    const alignCoords = ALIGN_POS[ver];
    for (let i = 0; i < alignCoords.length; i++) {
      for (let j = 0; j < alignCoords.length; j++) {
        if (
          (i === 0 && j === 0) ||
          (i === 0 && j === alignCoords.length - 1) ||
          (i === alignCoords.length - 1 && j === 0)
        ) {
          continue;
        }
        drawAlignmentPattern(alignCoords[i], alignCoords[j]);
      }
    }

    // Dummy format bits & dark module
    for (let i = 0; i <= 8; i++) {
      if (i !== 6) {
        setFuncModule(8, i, false);
        setFuncModule(i, 8, false);
      }
    }
    for (let i = 0; i < 8; i++) {
      setFuncModule(size - 1 - i, 8, false);
      setFuncModule(8, size - 1 - i, false);
    }
    setFuncModule(8, size - 8, true);

    // Version info for V7..V12
    if (ver >= 7) {
      let rem = ver;
      for (let i = 0; i < 12; i++) rem = (rem << 1) ^ ((rem >>> 11) * 0x1f25);
      const vBits = (ver << 12) | rem;
      for (let i = 0; i < 18; i++) {
        const bit = getBit(vBits, i);
        const a = size - 11 + (i % 3);
        const b = Math.floor(i / 3);
        setFuncModule(a, b, bit);
        setFuncModule(b, a, bit);
      }
    }

    // Place codewords in zigzag order
    let bitIdx = 0;
    for (let right = size - 1; right >= 1; right -= 2) {
      if (right === 6) right = 5;
      for (let vert = 0; vert < size; vert++) {
        for (let j = 0; j < 2; j++) {
          const x = right - j;
          const upward = ((right + 1) & 2) === 0;
          const y = upward ? size - 1 - vert : vert;
          if (!isFunc[y][x] && bitIdx < allCodewords.length * 8) {
            modules[y][x] = getBit(allCodewords[bitIdx >>> 3], 7 - (bitIdx & 7)) ? 1 : 0;
            bitIdx++;
          }
        }
      }
    }

    function drawFormatBits(mask) {
      // ECC Level L format indicator = 01
      const data = (0b01 << 3) | mask;
      let rem = data;
      for (let i = 0; i < 10; i++) rem = (rem << 1) ^ ((rem >>> 9) * 0x537);
      const fBits = ((data << 10) | rem) ^ 0x5412;

      for (let i = 0; i <= 5; i++) setFuncModule(8, i, getBit(fBits, i));
      setFuncModule(8, 7, getBit(fBits, 6));
      setFuncModule(8, 8, getBit(fBits, 7));
      setFuncModule(7, 8, getBit(fBits, 8));
      for (let i = 9; i < 15; i++) setFuncModule(14 - i, 8, getBit(fBits, i));

      for (let i = 0; i < 8; i++) setFuncModule(size - 1 - i, 8, getBit(fBits, i));
      for (let i = 8; i < 15; i++) setFuncModule(8, size - 15 + i, getBit(fBits, i));
      setFuncModule(8, size - 8, true);
    }

    function applyMask(mask) {
      for (let y = 0; y < size; y++) {
        for (let x = 0; x < size; x++) {
          if (isFunc[y][x]) continue;
          let inv = false;
          if (mask === 0) inv = (x + y) % 2 === 0;
          else if (mask === 1) inv = y % 2 === 0;
          else if (mask === 2) inv = x % 3 === 0;
          else if (mask === 3) inv = (x + y) % 3 === 0;
          else if (mask === 4) inv = (Math.floor(x / 3) + Math.floor(y / 2)) % 2 === 0;
          else if (mask === 5) inv = ((x * y) % 2) + ((x * y) % 3) === 0;
          else if (mask === 6) inv = (((x * y) % 2) + ((x * y) % 3)) % 2 === 0;
          else if (mask === 7) inv = (((x + y) % 2) + ((x * y) % 3)) % 2 === 0;
          if (inv) modules[y][x] ^= 1;
        }
      }
    }

    function penaltyScore() {
      let score = 0;
      for (let y = 0; y < size; y++) {
        let runColor = modules[y][0];
        let runLen = 1;
        for (let x = 1; x < size; x++) {
          if (modules[y][x] === runColor) {
            runLen++;
            if (runLen === 5) score += 3;
            else if (runLen > 5) score += 1;
          } else {
            runColor = modules[y][x];
            runLen = 1;
          }
        }
      }
      for (let x = 0; x < size; x++) {
        let runColor = modules[0][x];
        let runLen = 1;
        for (let y = 1; y < size; y++) {
          if (modules[y][x] === runColor) {
            runLen++;
            if (runLen === 5) score += 3;
            else if (runLen > 5) score += 1;
          } else {
            runColor = modules[y][x];
            runLen = 1;
          }
        }
      }
      for (let y = 0; y < size - 1; y++) {
        for (let x = 0; x < size - 1; x++) {
          const c = modules[y][x];
          if (c === modules[y][x + 1] && c === modules[y + 1][x] && c === modules[y + 1][x + 1]) {
            score += 3;
          }
        }
      }
      return score;
    }

    let bestMask = 0;
    let minPenalty = Infinity;
    for (let m = 0; m < 8; m++) {
      applyMask(m);
      drawFormatBits(m);
      const p = penaltyScore();
      if (p < minPenalty) {
        minPenalty = p;
        bestMask = m;
      }
      applyMask(m); // revert
    }
    applyMask(bestMask);
    drawFormatBits(bestMask);

    return { size, modules };
  }

  function toSvgDataUri(text, border = 3) {
    const { size, modules } = encodeMatrix(text);
    const total = size + border * 2;
    const parts = [];
    for (let y = 0; y < size; y++) {
      for (let x = 0; x < size; x++) {
        if (modules[y][x]) {
          parts.push(`M${x + border},${y + border}h1v1h-1z`);
        }
      }
    }
    const svg = `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 ${total} ${total}" shape-rendering="crispEdges"><rect width="100%" height="100%" fill="#FFFFFF"/><path d="${parts.join("")}" fill="#000000"/></svg>`;
    return "data:image/svg+xml;base64," + btoa(svg);
  }

  return { encodeMatrix, toSvgDataUri };
})();
