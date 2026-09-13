/**
 * Generates the Marketplace icon.
 *
 * Kept as a script rather than a committed binary nobody can regenerate: the
 * mark is the same one on the web app's sign-in page and in the activity bar —
 * a filled core inside a ring — and this is the one place its proportions are
 * written down.
 *
 * Writes a PNG by hand because adding an image library to build a 128px circle
 * would be the largest dependency in the extension. A PNG is a signature, an
 * IHDR, zlib-compressed scanlines, and an IEND.
 *
 *   node media/make-icon.mjs
 */

import { deflateSync } from "node:zlib";
import { writeFileSync } from "node:fs";

const SIZE = 128;
const SAMPLES = 4; // supersampling per axis, for edges that aren't jagged

const BACKGROUND = [0x0f, 0x0f, 0x0f];
const AMBER = [0xd9, 0xa0, 0x66];

const CENTER = SIZE / 2;
const RING_RADIUS = 46;
const RING_WIDTH = 5;
const CORE_RADIUS = 17;

/** Coverage of the mark at one point, 0..1, before supersampling. */
function markAt(x, y) {
  const distance = Math.hypot(x - CENTER, y - CENTER);
  if (distance <= CORE_RADIUS) return 1;
  if (Math.abs(distance - RING_RADIUS) <= RING_WIDTH / 2) return 0.55;
  return 0;
}

const raw = Buffer.alloc(SIZE * (SIZE * 4 + 1));
let cursor = 0;

for (let y = 0; y < SIZE; y++) {
  raw[cursor++] = 0; // filter: none
  for (let x = 0; x < SIZE; x++) {
    let coverage = 0;
    for (let sy = 0; sy < SAMPLES; sy++) {
      for (let sx = 0; sx < SAMPLES; sx++) {
        coverage += markAt(x + (sx + 0.5) / SAMPLES, y + (sy + 0.5) / SAMPLES);
      }
    }
    coverage /= SAMPLES * SAMPLES;

    for (let channel = 0; channel < 3; channel++) {
      raw[cursor++] = Math.round(
        BACKGROUND[channel] * (1 - coverage) + AMBER[channel] * coverage,
      );
    }
    raw[cursor++] = 255;
  }
}

const CRC_TABLE = Array.from({ length: 256 }, (_, n) => {
  let c = n;
  for (let k = 0; k < 8; k++) c = c & 1 ? 0xedb88320 ^ (c >>> 1) : c >>> 1;
  return c >>> 0;
});

function crc32(buffer) {
  let c = 0xffffffff;
  for (const byte of buffer) c = CRC_TABLE[(c ^ byte) & 0xff] ^ (c >>> 8);
  return (c ^ 0xffffffff) >>> 0;
}

function chunk(type, data) {
  const length = Buffer.alloc(4);
  length.writeUInt32BE(data.length);
  const body = Buffer.concat([Buffer.from(type, "ascii"), data]);
  const crc = Buffer.alloc(4);
  crc.writeUInt32BE(crc32(body));
  return Buffer.concat([length, body, crc]);
}

const ihdr = Buffer.alloc(13);
ihdr.writeUInt32BE(SIZE, 0);
ihdr.writeUInt32BE(SIZE, 4);
ihdr[8] = 8; // bit depth
ihdr[9] = 6; // colour type: RGBA
// bytes 10-12: compression, filter, interlace — all zero, the only values defined

writeFileSync(
  new URL("icon.png", import.meta.url),
  Buffer.concat([
    Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]),
    chunk("IHDR", ihdr),
    chunk("IDAT", deflateSync(raw, { level: 9 })),
    chunk("IEND", Buffer.alloc(0)),
  ]),
);

console.log(`wrote media/icon.png (${SIZE}x${SIZE})`);
