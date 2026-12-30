#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""tlmt - modding tool for The Last of Us Remastered (PS4 data, for the PC recompilation).

Reads straight from the game's .psarc archives; nothing has to be unpacked and the game is never written to.

  python3 tlmt.py paks ellie                          paks whose name contains "ellie"
  python3 tlmt.py list ellie                          the textures of actor50/ellie-tstrm.pak
  python3 tlmt.py export-tex ellie --png              all its textures, full size
  python3 tlmt.py find-tex joel-head-color            search every texture of the game
  python3 tlmt.py export-tex --name joel-head --png   export by texture name, whatever pak it is in
  python3 tlmt.py looks joel                          characters and the paks they are made of
  python3 tlmt.py export-mesh ellie                   the whole character for Blender: models/ellie.glb
  python3 tlmt.py make-mod smiley ellie_textures      a mod from the images changed in that folder
  python3 tlmt.py make-mod pack ellie.glb              a mod from a model edited in Blender
  python3 tlmt.py play smiley                         the game with that mod
  python3 tlmt.py unpack "actor50/ellie*"             raw files out of the archives

The game folder (with eboot.bin) is --game, or $TLOU_GAME, or a CUSA00552 folder beside this tool's folder.
Needs Python 3.8+ and numpy; Pillow for --png.
"""
import argparse
import fnmatch
import glob
import hashlib
import io
import json
import os
import re
import shutil
import struct
import subprocess
import sys
import threading
import time
import zipfile
import zlib

try:
    import numpy as np
except ImportError:
    sys.exit('This tool needs numpy: pip install numpy pillow')

MAIN = 'build/ps4/main/'
TOOL = os.path.dirname(os.path.abspath(__file__))
DATA = os.environ.get('TLMT_DATA') or TOOL        # where mods/ and models/ are (the .exe has its own files elsewhere)
PAK_MAGIC = 0xA79      # low 16 bits; model and level paks 0x00000A79, texture dictionaries 0x00010A79
ITEM_MAGIC = 0x12345
INDEX_VERSION = 4

# DXGI format: (name, pixels per block side, bytes per block or pixel). All formats that occur in the game.
FORMATS = {
    71: ('BC1_UNORM', 4, 8), 72: ('BC1_UNORM_SRGB', 4, 8),
    77: ('BC3_UNORM', 4, 16), 78: ('BC3_UNORM_SRGB', 4, 16),
    80: ('BC4_UNORM', 4, 8), 83: ('BC5_UNORM', 4, 16),
    96: ('BC6H_SF16', 4, 16),                            # HDR: the levels' baked lightmaps
    98: ('BC7_UNORM', 4, 16), 99: ('BC7_UNORM_SRGB', 4, 16),
    87: ('B8G8R8A8_UNORM', 1, 4), 91: ('B8G8R8A8_UNORM_SRGB', 1, 4),
    35: ('R16G16_UNORM', 1, 4),
}


class Stop(ValueError):
    """Something the user has to change: what is wrong, and what to do about it, step by step."""

    def __init__(self, what, *steps):
        self.what, self.steps = what, steps
        text = what
        if steps:
            text += '\n\nWhat to do:\n' + '\n'.join(f'{i}. {s}' for i, s in enumerate(steps, 1))
        super().__init__(text)


def u16(b, o): return struct.unpack_from('<H', b, o)[0]
def u32(b, o): return struct.unpack_from('<I', b, o)[0]
def u64(b, o): return struct.unpack_from('<Q', b, o)[0]


# ---- .psarc archives -------------------------------------------------------------------------------------------

class Psarc:
    """A PlayStation archive (version 1.4, zlib): big-endian header, table of contents, 64 KiB blocks."""

    def __init__(self, path):
        self.path = path
        self.file, self.lock = open(path, 'rb'), threading.Lock()
        head = self.file.read(32)
        if head[:4] != b'PSAR' or head[8:12] != b'zlib':
            raise ValueError(f'{path}: not a zlib .psarc')
        toc_size, entry_size, count, self.block, _flags = struct.unpack('>5I', head[12:32])
        if entry_size != 30:
            raise ValueError(f'{path}: unexpected table entry size {entry_size}')
        toc = self.file.read(toc_size - 32)
        self.entries = []                       # (first block, size, file offset)
        digests = {}
        for i in range(count):
            e = toc[i * 30:i * 30 + 30]
            digests[e[:16]] = i
            self.entries.append((int.from_bytes(e[16:20], 'big'), int.from_bytes(e[20:25], 'big'),
                                 int.from_bytes(e[25:30], 'big')))
        sizes = toc[count * 30:]
        self.sizes = struct.unpack(f'>{len(sizes) // 2}H', sizes[:len(sizes) // 2 * 2])
        # Entry 0 is the list of names: one per line in the disc archives, NUL-separated in patch.psarc.
        names = self.read(0, 0, self.entries[0][1]).decode('latin1')
        self.names = [n for n in re.split('[\n\0]', names) if n]
        if len(self.names) != count - 1:
            raise ValueError(f'{path}: {len(self.names)} names for {count - 1} files')
        # Which entry a name belongs to is in the entry: the MD5 of the name. (patch.psarc is sorted by it.)
        self.numbers = {n: digests[hashlib.md5(n.encode('latin1')).digest()] for n in self.names}

    def blocks(self, i, start, end):
        """The bytes [start, end) of file number i, in pieces."""
        block, size, off = self.entries[i]
        end = min(end, size)
        pos = 0
        while pos < end:
            stored = self.sizes[block]
            want = min(self.block, size - pos)
            stored = stored or self.block        # 0: a whole block, not compressed
            if pos + want > start:
                with self.lock:                      # (the app reads from several threads)
                    self.file.seek(off)
                    data = self.file.read(stored)
                if stored != want or (data[:1] == b'\x78' and want < self.block):
                    try:
                        data = zlib.decompress(data)
                    except zlib.error:
                        pass                     # (a short last block that is stored as it is)
                data = data[:want]
                if len(data) != want:
                    raise ValueError(f'{self.path}: damaged block in file {i} at {pos:#x}')
                yield data[max(0, start - pos):end - pos]
            off += stored
            pos += want
            block += 1

    def read(self, i, start, length):
        return b''.join(self.blocks(i, start, start + length))


class GameFile:
    """One file inside an archive, readable at any offset."""

    def __init__(self, archive, number, path):
        self.archive, self.number, self.path = archive, number, path
        self.size = archive.entries[number][1]

    def read(self, off, size):
        return self.archive.read(self.number, off, size)


class ChangedFile:
    """A file with other bytes in some places, as the game sees it with a mod."""

    def __init__(self, source, edits):
        self.source, self.edits, self.path, self.size = source, edits, source.path, source.size

    def read(self, off, size):
        data = bytearray(self.source.read(off, size))
        for at, new in self.edits:
            lo, hi = max(at, off), min(at + len(new), off + len(data))
            if lo < hi:
                data[lo - off:hi - off] = new[lo - at:hi - at]
        return bytes(data)


class DiskFile:
    def __init__(self, path):
        self.path = path
        self.size = os.path.getsize(path)

    def read(self, off, size):
        with open(self.path, 'rb') as f:
            f.seek(off)
            return f.read(size)


def short(path):
    return path[len(MAIN):] if path.startswith(MAIN) else path


def find_update(game):
    """The folder of an update kept beside the game (CUSA00552-patch), found the way the port does it, or None."""
    chosen, game = os.environ.get('TLOU_UPDATE', ''), os.path.abspath(game)
    if chosen == '0':
        return None
    for folder in [chosen] if chosen else [game + '-patch', game + '-update']:
        for root in (os.path.join(folder, 'uroot'), folder):
            if os.path.isfile(os.path.join(root, 'eboot.bin')) and os.path.isfile(os.path.join(root, 'sce_sys', 'param.sfo')):
                return root
    return None


class Game:
    """The files of the game as it sees them: the disc's archives with the update's patch.psarc over them."""

    def __init__(self, root):
        self.root = root
        self.files = {}      # path below the game folder -> GameFile
        self.copies = {}     # the same -> every GameFile the game may use for it (levels repeat some models)
        self._dict_files = None
        self._dicts = {}
        self.update = find_update(root)
        main = {os.path.basename(p): p for d in (root, self.update) if d for p in glob.glob(os.path.join(d, MAIN, '*.psarc'))}
        main = list(main.values())                          # (an archive of the update counts instead of the game's)
        # Where a file is in several archives, common and sp-common are the ones single player always has.
        first = {'core': 0, 'common': 1, 'sp-common': 2, 'mp-common': 8, 'mp-levels': 9}
        main.sort(key=lambda p: (first.get(os.path.basename(p)[:-6], 5), p))
        mounts = [(self.layer('patch.psarc'), '')]
        mounts += [(p, MAIN + ('bin/' if os.path.basename(p) == 'bin.psarc' else '')) for p in main]
        mounts += [(self.layer('data.psarc'), 'data/')]
        self.archives = []
        for path, prefix in mounts:
            if not os.path.isfile(path):
                continue
            a = Psarc(path)
            self.archives.append(path)
            for name, i in a.numbers.items():
                name = prefix + name
                f = GameFile(a, i, name)
                if name not in self.files:
                    self.files[name], self.copies[name] = f, [f]
                elif self.files[name].archive.path != mounts[0][0]:    # (a file in patch.psarc hides all others)
                    self.copies[name].append(f)

    def layer(self, name):
        """The path of a file as the port sees it: the update's, else the game's."""
        path = os.path.join(self.update or self.root, name)
        return path if os.path.isfile(path) else os.path.join(self.root, name)

    def file(self, where):
        """The file for a short path of the index."""
        return self.files[MAIN + where if MAIN + where in self.files else where]

    def match(self, text):
        """Files for what the user typed: a path, a pattern with *, or a pak's name without folder and ending."""
        text = text.replace('\\', '/')
        for name in (text, MAIN + text):
            if name in self.files:
                return [self.files[name]]
        if any(c in text for c in '*?['):
            return [f for n, f in sorted(self.files.items())
                    if fnmatch.fnmatch(short(n), text) or fnmatch.fnmatch(n, text)]
        found = []
        for folder in ('actor50', 'pak32', 'texturedict1'):
            for end in ('-tstrm.pak', '.pak'):
                f = self.files.get(f'{MAIN}{folder}/{text}{end}')
                if f:
                    found.append(f)
                    break
        return found

    def pak(self, text):
        if os.path.isfile(text):
            return Pak(DiskFile(text))
        found = self.match(text)
        if len(found) == 1:
            return Pak(found[0])
        if found:
            sys.exit(f'"{text}" is not clear, use one of: ' + ', '.join(short(f.path) for f in found[:20]))
        near = [short(n) for n in sorted(self.files) if n.endswith('.pak') and text.lower() in n.lower()]
        sys.exit(f'No pak named "{text}".' + (' Similar: ' + ', '.join(near[:20]) if near else ''))

    # Texture dictionaries hold the full-size textures; model and level paks only copies up to 64x64.
    def dictionaries(self):
        if self._dict_files is None:
            order = {'common': 0, 'sp-common': 1, 'mp-common': 3}
            names = [n for n in self.files if n.startswith(MAIN + 'texturedict1/') and n.endswith('.pak')]
            self._dict_files = sorted(names, key=lambda n: (order.get(dict_name(n), 4 if '/coop-' in n else 2), n))
        return self._dict_files

    def dictionary(self, name):
        if name not in self._dicts:
            self._dicts[name] = {t.key: t for t in Pak(self.files[name]).textures()}
        return self._dicts[name]

    def full_size(self, tex):
        """(the texture's full-size version, dictionary name), or (tex, None) when the pak itself has all of it."""
        for name in self.dictionaries():
            t = self.dictionary(name).get(tex.key)
            if t:
                return t, dict_name(name)
        return tex, None


def dict_name(path):
    return path.rsplit('/', 1)[-1].replace('-tstrm', '').replace('.pak', '')


def find_game(args):
    here = os.path.dirname(DATA)
    for root in (args.game, os.environ.get('TLOU_GAME'), os.path.join(here, 'CUSA00552')):
        if root:
            if os.path.isfile(os.path.join(root, 'eboot.bin')) and os.path.isdir(os.path.join(root, MAIN)):
                return Game(os.path.abspath(root))
            if root == args.game:
                break
    sys.exit('Game folder not found. Give the folder that has eboot.bin and build/ in it: '
             'tlmt.py --game /path/to/CUSA00552 ...')


# ---- Naughty Dog paks (the format of Uncharted: The Nathan Drake Collection) -------------------------------------

class Pak:
    """Header, pointer fix-up table, pages of resource items, then a raw data block (texture data)."""

    def __init__(self, source):
        self.source = source
        head = source.read(0, 0x40)
        if len(head) < 0x24 or (u32(head, 0) & 0xFFFF) != PAK_MAGIC:
            raise ValueError(f'{short(source.path)}: not a Naughty Dog pak')
        self.version = u32(head, 0)
        self.header_size = u32(head, 4)
        count, table = u32(head, 0x10), u32(head, 0x14)
        self.data_size = u32(head, 0x20)
        hdr = self.header = source.read(0, self.header_size)
        self._fixups = None
        self.pages = [(u32(hdr, table + i * 12), u32(hdr, table + i * 12 + 4)) for i in range(count)]
        self.data_start = self.pages[-1][0] + self.pages[-1][1]     # the data block follows the last page
        everything = source.read(0, self.data_start)
        self.page_data = [everything[o:o + s] for o, s in self.pages]
        self.items = []                                             # (page, offset in it, type, name)
        for pi, page in enumerate(self.page_data):
            for e in range(u16(page, 0x12)):
                eo = 0x14 + e * 16
                if u32(page, eo + 12) != ITEM_MAGIC:
                    break
                off = u32(page, eo + 8)
                self.items.append((pi, off, self.cstr(pi, u64(page, off + 8)), self.cstr(pi, u64(page, eo))))

    @property
    def fixups(self):
        """(page, offset) -> target page, for every pointer in the pages. Entries: page, 0, target page, 0, u32 offset."""
        if self._fixups is None:
            at = u32(self.header, 0x1C)
            first, count = u32(self.header, at + 4), u32(self.header, at + 8)
            count = min(count, (len(self.header) - first) // 8)
            table = np.frombuffer(self.header, '<u4', count * 2, first).reshape(-1, 2)
            self._fixups = dict(zip(zip((table[:, 0] & 0xFF).tolist(), table[:, 1].tolist()),
                                    (table[:, 0] >> 16 & 0xFF).tolist()))
        return self._fixups

    def ptr(self, page, off):
        """The pointer stored there as (page, offset), or None."""
        target = self.fixups.get((page, off))
        return None if target is None else (target, u64(self.page_data[page], off))

    def items_of(self, kind):
        return [(p, o, n) for p, o, k, n in self.items if k == kind]

    def cstr(self, page, off):
        b = self.page_data[page]
        end = b.find(b'\0', off)
        return b[off:end if end >= 0 else len(b)].decode('latin1')

    def textures(self):
        return [Texture(self, p, o) for p, o, kind, _ in self.items if kind == 'VRAM_DESC']


class Texture:
    def __init__(self, pak, page, item_off):
        b = pak.page_data[page]
        d = item_off + 0x20
        self.pak = pak
        self.data_off = u64(b, d + 0x08)
        self.size = u32(b, d + 0x10)
        self.hash32 = u32(b, d + 0x14)
        self.fmt = u32(b, d + 0x1C)
        self.flags = u32(b, d + 0x20)
        self.mips = u32(b, d + 0x24)
        self.width = u32(b, d + 0x28)
        self.height = u32(b, d + 0x2C)
        self.faces = (self.flags >> 24) or 1                        # 6: cube map
        source = pak.cstr(page, u64(b, d + 0x38))                   # z:/t1ps4/.../texture1/<art path>/<hash>.ndb
        self.key = source[:-4] if source.endswith('.ndb') else source

    @property
    def art_path(self):
        path = self.key.split('/texture1/', 1)[-1]
        return path.rsplit('/', 1)[0]

    @property
    def cook(self):
        return self.key.rsplit('/', 1)[-1]

    @property
    def fmt_name(self):
        return FORMATS[self.fmt][0] if self.fmt in FORMATS else f'DXGI {self.fmt}'

    def raw(self):
        return self.pak.source.read(self.pak.data_start + self.data_off, self.size)


# ---- PS4 texture layout ------------------------------------------------------------------------------------------
# Mips from large to small; each is made of tiles of 8x8 elements (an element is a 4x4 block for BC formats, else a
# pixel), padded to whole tiles, tiles row by row, elements in a tile in Morton order. A cube map has 8 slices in
# every mip: the 6 faces and 2 unused ones.

MORTON = np.array([(x & 1) | (y & 1) << 1 | (x & 2) << 1 | (y & 2) << 2 | (x & 4) << 2 | (y & 4) << 3
                   for y in range(8) for x in range(8)])


def levels(tex):
    """Per mip: width, height, elements across and down, bytes of one slice."""
    _, block, bpe = FORMATS[tex.fmt]
    for i in range(tex.mips):
        w, h = max(1, tex.width >> i), max(1, tex.height >> i)
        ew, eh = (w + block - 1) // block, (h + block - 1) // block
        yield w, h, ew, eh, ((ew + 7) & ~7) * ((eh + 7) & ~7) * bpe


def slices(tex):
    return 8 if tex.faces == 6 else tex.faces


def linear(tex):
    """The texture as plain rows: [face][mip] -> bytes."""
    if tex.fmt not in FORMATS:
        raise ValueError(f'{tex.fmt_name} is not supported')
    bpe = FORMATS[tex.fmt][2]
    raw = tex.raw()
    if sum(s for *_, s in levels(tex)) * slices(tex) != tex.size or len(raw) != tex.size:
        raise ValueError(f'unexpected data size {tex.size}')
    faces = [[] for _ in range(tex.faces)]
    pos = 0
    for _w, _h, ew, eh, size in levels(tex):
        pw, ph = (ew + 7) & ~7, (eh + 7) & ~7
        for face in range(slices(tex)):
            if face < tex.faces:
                tiles = np.frombuffer(raw, np.uint8, size, pos).reshape(ph // 8, pw // 8, 64, bpe)
                rows = tiles[:, :, MORTON].reshape(ph // 8, pw // 8, 8, 8, bpe).transpose(0, 2, 1, 3, 4)
                faces[face].append(rows.reshape(ph, pw, bpe)[:eh, :ew].tobytes())
            pos += size
    return faces


# ---- DDS and PNG -------------------------------------------------------------------------------------------------

def dds(fmt, width, height, faces):
    """A DDS file with a DX10 header, all mips; the pixels are the game's own, not converted."""
    _, block, bpe = FORMATS[fmt]
    mips, cube = len(faces[0]), len(faces) == 6
    pitch = (width + block - 1) // block * bpe * ((height + block - 1) // block if block > 1 else 1)
    flags = 0x1 | 0x2 | 0x4 | 0x1000 | 0x20000 | (0x80000 if block > 1 else 0x8)
    caps = 0x1000 | (0x400008 if mips > 1 else 0) | (0x8 if cube else 0)
    head = struct.pack('<4s7I44x', b'DDS ', 124, flags, height, width, pitch, 0, mips)
    head += struct.pack('<II4s5I', 32, 0x4, b'DX10', 0, 0, 0, 0, 0)
    head += struct.pack('<5I', caps, 0xFE00 if cube else 0, 0, 0, 0)
    head += struct.pack('<5I', fmt, 3, 0x4 if cube else 0, 1, 0)
    return head + b''.join(b''.join(f) for f in faces)


def png16(rgb):
    """A 16-bit RGB PNG (Pillow cannot write one)."""
    h, w = rgb.shape[:2]
    rows = rgb.astype('>u2').reshape(h, -1).view(np.uint8)
    data = np.concatenate([np.zeros((h, 1), np.uint8), rows], 1).tobytes()

    def chunk(kind, body):
        return struct.pack('>I', len(body)) + kind + body + struct.pack('>I', zlib.crc32(kind + body))
    return (b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', w, h, 16, 2, 0, 0, 0)) +
            chunk(b'IDAT', zlib.compress(data, 6)) + chunk(b'IEND', b''))


def picture(fmt, width, height, data):
    """One mip as a Pillow image."""
    from PIL import Image
    if fmt in (87, 91):
        return Image.frombytes('RGBA', (width, height), data, 'raw', 'BGRA')
    plain = {72: 71, 78: 77, 99: 98}.get(fmt, fmt)       # same pixels; Pillow does not know every sRGB name
    im = Image.open(io.BytesIO(dds(plain, width, height, [[data]])))
    im.load()
    if fmt == 83:                                        # normal map: X and Y are stored, Z follows from them
        a = np.asarray(im.convert('RGB')).copy()
        xy = a[..., :2].astype(np.float32) / 127.5 - 1
        z = np.sqrt(np.clip(1 - (xy ** 2).sum(-1), 0, 1))
        a[..., 2] = (z * 127.5 + 127.5).round()
        return Image.fromarray(a)
    if im.mode == 'RGBA' and im.getextrema()[3] == (255, 255):
        im = im.convert('RGB')
    return im


def png_bytes(tex, faces):
    """The largest mip as a PNG; a cube map as its six faces side by side (+X -X +Y -Y +Z -Z)."""
    if tex.fmt == 35:
        rg = np.frombuffer(faces[0][0], '<u2').reshape(tex.height, tex.width, 2)
        return png16(np.dstack([rg, np.zeros_like(rg[..., :1])]))
    ims = [picture(tex.fmt, tex.width, tex.height, f[0]) for f in faces]
    im = ims[0]
    if len(ims) > 1:
        from PIL import Image
        im = Image.new('RGB', (tex.width * len(ims), tex.height))
        for i, face in enumerate(ims):
            im.paste(face, (i * tex.width, 0))
    out = io.BytesIO()
    im.save(out, 'PNG')
    return out.getvalue()


# ---- index of every texture (for find-tex and export-tex --name) ---------------------------------------------------

def cache_file(name='textures.json'):
    base = os.environ.get('LOCALAPPDATA') if os.name == 'nt' else os.environ.get('XDG_CACHE_HOME')
    return os.path.join(base or os.path.expanduser('~/.cache'), 'tlou-modtools', name)


_loaded = {}


def cached(game, name, make):
    """The result of make(), kept in a file until the game's archives or this tool's version of it change."""
    if name in _loaded:
        return _loaded[name]
    stamp = [INDEX_VERSION] + [[p, os.path.getsize(p), int(os.path.getmtime(p))] for p in game.archives]
    path = cache_file(name)
    try:
        with open(path, encoding='utf-8') as f:
            saved = json.load(f)
        if saved['stamp'] == stamp:
            _loaded[name] = saved['data']
            return saved['data']
    except (OSError, ValueError, KeyError):
        pass
    data = _loaded[name] = make()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path + '.tmp', 'w', encoding='utf-8') as f:
        json.dump({'stamp': stamp, 'data': data}, f)
    os.replace(path + '.tmp', path)
    return data


on_progress = None                                       # the app sets this: called with (what, done, of how many)


def progress(what, things):
    for i, thing in enumerate(things):
        if on_progress and i % 20 == 0:
            on_progress(what, i, len(things))
        if sys.stderr.isatty() and i % 20 == 0:
            print(f'\r{what} (only the first time): {i * 100 // len(things)}%', end='', file=sys.stderr)
        yield thing
    if sys.stderr.isatty():
        print('\r' + ' ' * 79 + '\r', end='', file=sys.stderr)


def texture_index(game):
    """key -> [width, height, format, faces, path of the file with the largest copy, [other files]]"""
    def make():
        index = {}
        names = game.dictionaries() + sorted(n for n in game.files if n.endswith('.pak') and '/texturedict1/' not in n)
        for name in progress('Making the list of all textures', names):
            for t in Pak(game.files[name]).textures():
                had = index.get(t.key)
                if had is None:
                    index[t.key] = [t.width, t.height, t.fmt, t.faces, short(name), []]
                elif t.width * t.height > had[0] * had[1]:
                    had[5].append(had[4])
                    had[:5] = [t.width, t.height, t.fmt, t.faces, short(name)]
                else:
                    had[5].append(short(name))
        return index
    return cached(game, 'textures.json', make)


def art_path(key):
    return key.split('/texture1/', 1)[-1].rsplit('/', 1)[0]


def search(game, text):
    text = text.lower()
    return sorted(((k, v) for k, v in texture_index(game).items() if text in art_path(k).lower()),
                  key=lambda kv: art_path(kv[0]))


# ---- encoding edited images ----------------------------------------------------------------------------------------
# Every encoder takes blocks as an array (count, 16 pixels, channels) of uint8 and returns (count, bytes per block).

def bc1_blocks(px):
    """Opaque BC1: end points along the main axis of the colours, then two least-squares refinements."""
    px = px[..., :3].astype(np.float32)
    n = len(px)
    mean = px.mean(1)
    cen = px - mean[:, None]
    cov = np.einsum('nki,nkj->nij', cen, cen)
    axis = np.ones((n, 3), np.float32)
    for _ in range(8):
        axis = np.einsum('nij,nj->ni', cov, axis)
        axis /= np.maximum(np.linalg.norm(axis, axis=1, keepdims=True), 1e-9)
    t = np.einsum('nki,ni->nk', cen, axis)
    top = np.array([31, 63, 31])

    def quant(e):
        return np.clip(np.round(np.clip(e, 0, 255) * top / 255).astype(np.int32), 0, top)

    def assign(q0, q1):
        def expand(q):
            return np.stack([q[:, 0] << 3 | q[:, 0] >> 2, q[:, 1] << 2 | q[:, 1] >> 4, q[:, 2] << 3 | q[:, 2] >> 2],
                            1).astype(np.float32)
        a, b = expand(q0), expand(q1)
        colours = np.stack([a, b, (2 * a + b) / 3, (a + 2 * b) / 3], 1)
        dist = ((px[:, :, None] - colours[:, None]) ** 2).sum(-1)
        return dist.argmin(-1), dist.min(-1).sum(1)

    q0, q1 = quant(mean + axis * t.max(1, keepdims=True)), quant(mean + axis * t.min(1, keepdims=True))
    idx, err = assign(q0, q1)
    weights = np.array([1, 0, 2 / 3, 1 / 3], np.float32)
    for _ in range(2):
        wa = weights[idx]
        wb = 1 - wa
        aa, bb, ab = (wa * wa).sum(1), (wb * wb).sum(1), (wa * wb).sum(1)
        xa, xb = (wa[..., None] * px).sum(1), (wb[..., None] * px).sum(1)
        det = aa * bb - ab * ab
        ok = np.abs(det) > 1e-6
        safe = np.where(ok, det, 1)[:, None]
        r0 = quant((xa * bb[:, None] - xb * ab[:, None]) / safe)
        r1 = quant((xb * aa[:, None] - xa * ab[:, None]) / safe)
        ridx, rerr = assign(r0, r1)
        better = ok & (rerr < err)
        q0[better], q1[better], idx[better], err[better] = r0[better], r1[better], ridx[better], rerr[better]
    c0, c1 = (q[:, 0] << 11 | q[:, 1] << 5 | q[:, 2] for q in (q0, q1))
    swap = c0 < c1                                       # c0 > c1 selects the mode with 4 colours
    c0, c1 = np.where(swap, c1, c0), np.where(swap, c0, c1)
    idx = np.where(swap[:, None], idx ^ 1, idx)
    idx = np.where((c0 == c1)[:, None], 0, idx)
    out = np.empty((n, 2), '<u4')
    out[:, 0] = c0 | c1 << 16
    out[:, 1] = (idx.astype(np.uint32) << (2 * np.arange(16, dtype=np.uint32))).sum(1)
    return out.view(np.uint8).reshape(n, 8)


def bc4_blocks(px, channel=0):
    """One channel, 8 steps between the smallest and the largest value of the block."""
    px = px[..., channel].astype(np.float32)
    hi, lo = px.max(1), px.min(1)
    step = np.round((hi[:, None] - px) / np.maximum(hi - lo, 1)[:, None] * 7).astype(np.int64)
    code = np.array([0, 2, 3, 4, 5, 6, 7, 1], np.uint64)[step]
    code[hi == lo] = 0
    bits = (code << (3 * np.arange(16, dtype=np.uint64))).sum(1, dtype=np.uint64)
    out = hi.astype(np.uint64) | lo.astype(np.uint64) << np.uint64(8) | bits << np.uint64(16)
    return out.astype('<u8').view(np.uint8).reshape(-1, 8)


# format: (channels of the image that count, encoder)
ENCODERS = {
    71: (3, bc1_blocks), 72: (3, bc1_blocks),
    77: (4, lambda px: np.concatenate([bc4_blocks(px, 3), bc1_blocks(px)], 1)),
    78: (4, lambda px: np.concatenate([bc4_blocks(px, 3), bc1_blocks(px)], 1)),
    80: (1, bc4_blocks),
    83: (2, lambda px: np.concatenate([bc4_blocks(px, 0), bc4_blocks(px, 1)], 1)),
    87: (4, lambda px: px[:, 0, [2, 1, 0, 3]]), 91: (4, lambda px: px[:, 0, [2, 1, 0, 3]]),
}


def channels(image, count):
    """A Pillow image as an array with `count` channels."""
    if count == 1:
        a = np.asarray(image if image.mode == 'L' else image.convert('RGB').getchannel(0))
        return a[..., None]
    return np.asarray(image.convert('RGBA' if count == 4 else 'RGB'))[..., :count]


def encode_image(image, tex):
    """(all mips of `tex` with the edited image in them, share of changed pixels), or None when nothing is changed.
    Blocks without a change keep the game's own data, so nothing around an edit loses quality."""
    from PIL import Image
    if tex.faces != 1 or tex.fmt not in ENCODERS:
        raise ValueError(f'a PNG cannot be put into {"a cube map" if tex.faces != 1 else tex.fmt_name}; edit its DDS file')
    count, encode = ENCODERS[tex.fmt]
    _, block, bpe = FORMATS[tex.fmt]
    mips = linear(tex)[0]
    original = picture(tex.fmt, tex.width, tex.height, mips[0])
    old = channels(original, count)
    if image.size != (tex.width, tex.height):
        print(f'    {image.size[0]}x{image.size[1]} resized to the game\'s {tex.width}x{tex.height}')
        image = image.resize((tex.width, tex.height), Image.LANCZOS)
    if count == 4 and 'A' not in image.getbands() and 'transparency' not in image.info:
        print('    the image has no transparency, the game\'s own is kept')
        image = image.convert('RGB')
        image.putalpha(original.convert('RGBA').getchannel(3))
    new = channels(image, count)
    changed = (new != old).any(-1)
    if not changed.any():
        return None
    share = changed.mean()
    if tex.fmt in (71, 72) and original.mode == 'RGBA':
        print('    note: this texture has see-through pixels; changed places become solid')
    out = []
    current = new.astype(np.float32)
    for (w, h, ew, eh, _), data in zip(levels(tex), mips):
        if current.shape[:2] != (h, w):                  # half the size: mean of 2x2 pixels
            fy, fx = current.shape[0] // h, current.shape[1] // w
            current = current.reshape(h, fy, w, fx, count).mean((1, 3))
            changed = changed.reshape(h, fy, w, fx).any((1, 3))
        def blocks(a):
            a = np.pad(a, ((0, eh * block - h), (0, ew * block - w)) + ((0, 0),) * (a.ndim - 2), mode='edge')
            a = a.reshape(eh, block, ew, block, -1).transpose(0, 2, 1, 3, 4)
            return a.reshape(eh * ew, block * block, -1)
        todo = np.nonzero(blocks(changed).any((1, 2)))[0]
        result = np.frombuffer(data, np.uint8).reshape(-1, bpe).copy()
        pixels = blocks(np.clip(np.round(current), 0, 255).astype(np.uint8))
        for i in range(0, len(todo), 32768):
            part = todo[i:i + 32768]
            result[part] = encode(pixels[part])
        out.append(result.tobytes())
    return out, share


def read_dds(path, tex):
    """The mips of a DDS file that has the texture's format and size: [face][mip] -> bytes."""
    with open(path, 'rb') as f:
        data = f.read()
    if data[:4] != b'DDS ' or data[84:88] != b'DX10':
        raise ValueError('not a DDS file with a DX10 header')
    height, width, mips, fmt = u32(data, 12), u32(data, 16), u32(data, 28), u32(data, 128)
    if (width, height, mips, fmt) != (tex.width, tex.height, tex.mips, tex.fmt):
        name = FORMATS[fmt][0] if fmt in FORMATS else f'DXGI {fmt}'
        raise ValueError(f'it has {width}x{height}, {mips} mips, {name}; the game needs '
                         f'{tex.width}x{tex.height}, {tex.mips} mips, {tex.fmt_name}')
    faces, pos = [], 148
    for _ in range(tex.faces):
        faces.append([])
        for *_, ew, eh, _ in levels(tex):
            n = ew * eh * FORMATS[fmt][2]
            faces[-1].append(data[pos:pos + n])
            pos += n
    if len(data) < pos:
        raise ValueError('the file is cut off')
    return faces


def tiled(tex, faces, first):
    """The data block of `tex` (inverse of linear) from a full chain, whose mip `first` is the texture's largest."""
    bpe = FORMATS[tex.fmt][2]
    raw, out = tex.raw(), []
    pos = 0
    for i, (_w, _h, ew, eh, size) in enumerate(levels(tex)):
        pw, ph = (ew + 7) & ~7, (eh + 7) & ~7
        for face in range(slices(tex)):
            if face < len(faces):
                full = np.zeros((ph, pw, bpe), np.uint8)
                full[:eh, :ew] = np.frombuffer(faces[face][first + i], np.uint8).reshape(eh, ew, bpe)
                rows = full.reshape(ph // 8, 8, pw // 8, 8, bpe).transpose(0, 2, 1, 3, 4).reshape(ph // 8, pw // 8, 64, bpe)
                cells = np.empty_like(rows)
                cells[:, :, MORTON] = rows
                out.append(cells.tobytes())
            else:
                out.append(raw[pos:pos + size])
            pos += size
    return b''.join(out)


# ---- models ------------------------------------------------------------------------------------------------------------

SEM_POS, SEM_UV, SEM_NORMAL, SEM_TANGENT, SEM_COLOR = 0, 1, 2, 3, 4
UV_SEMANTICS = (SEM_UV, 12, 11)                          # (the first one a mesh has becomes UVMap in Blender)
VERTEX_TYPES = {0x02: ('<f4', 4), 0x06: ('<f4', 3), 0x10: ('<f4', 2)}      # last byte of a stream's format
SKELETON_MAGIC = b'\x04\x01HA'
SHADOW = 'shadowblocker'                                 # material of the invisible meshes that only cast shadows
COLOR_SLOTS = ('Color1Map', 'FurColorMap')
NORMAL_SLOTS = ('Normal1Map',)
ALPHA_SLOTS = ('TransparencyMap', 'HairAlphaMap')


def name_hash(text):
    """The game's 32-bit id of a name (CRC-32 without reflection, starting at 0)."""
    h = 0
    for c in text.encode('latin1'):
        h ^= c << 24
        for _ in range(8):
            h = ((h << 1) ^ 0x04C11DB7 if h & 0x80000000 else h << 1) & 0xFFFFFFFF
    return h


class Submesh:
    """One draw of GEOMETRY_1 with its arrays (metres, Y up, the pose the skeleton was made in)."""

    def __init__(self, pak, page, off, index):
        b = pak.page_data[page]
        self.index, self.record = index, (page, off)
        self.name = pak.cstr(*pak.ptr(page, off + 0x08))        # <piece>|<groups>|<mesh>|<shape>_partition0
        self.piece = self.name.split('|')[0]
        self.material = pak.cstr(*pak.ptr(page, off + 0x48))
        self.short = self.material.split(',')[0].split('/')[-1].replace(':default', '').replace(':', '-')
        n = self.vertices = u32(b, off + 0x1C)
        self.indices = u32(b, off + 0x20)
        self.streams = {}                                       # semantic -> array
        tp, to = pak.ptr(page, off + 0x30)
        for s in range(u32(b, off + 0x24)):
            e = to + s * 0x18
            fp, fo = pak.ptr(tp, e + 8)
            fmt = pak.page_data[fp][fo:fo + 4]
            dp, do = pak.ptr(tp, e + 16)
            if fmt[3] not in VERTEX_TYPES:
                raise ValueError(f'{self.name}: unknown vertex format {fmt.hex()}')
            kind, count = VERTEX_TYPES[fmt[3]]
            if u16(pak.page_data[tp], e + 2) != 4 * count:
                raise ValueError(f'{self.name}: stride {u16(pak.page_data[tp], e + 2)} for format {fmt.hex()}')
            self.streams[fmt[0]] = np.frombuffer(pak.page_data[dp], kind, n * count, do).reshape(n, count)
        ip, io_ = pak.ptr(page, off + 0x40)
        self.tris = np.frombuffer(pak.page_data[ip], '<u2', self.indices, io_)
        self.skin = None                                        # (influences per vertex, joints, weights), flat
        at = pak.ptr(page, off + 0x60)
        if at:
            total, arrays = u32(pak.page_data[at[0]], at[1] + 4), []
            for k, (kind, count) in enumerate((('<u2', n), ('<u2', n), ('<u2', total), ('<f4', total))):
                p, o = pak.ptr(at[0], at[1] + 8 + k * 8)
                arrays.append(np.frombuffer(pak.page_data[p], kind, count, o))
            if int(arrays[0].sum()) != total:
                raise ValueError(f'{self.name}: the skin influences do not add up')
            self.skin = (arrays[0], arrays[2], arrays[3])


def read_submeshes(pak):
    out = []
    for page, off, _ in pak.items_of('GEOMETRY_1'):
        table = pak.ptr(page, off + 0x30)
        for i in range(u32(pak.page_data[page], off + 0x28) if table else 0):
            out.append(Submesh(pak, table[0], table[1] + i * 0x88, i))
    return out


def read_materials(pak):
    """{full material name: {'textures': [(slot, texture key)], 'params': {name: [floats]}, 'options': {shader options}}}"""
    out = {}
    for page, off, _ in pak.items_of('GEOMETRY_1'):
        table = pak.ptr(page, off + 0x70)
        for i in range(u32(pak.page_data[page], off + 0x68) if table else 0):
            mp, m = table[0], table[1] + i * 0x48
            b = pak.page_data[mp]
            mat = {'textures': [], 'params': {}, 'options': set()}
            opt, par, tex = pak.ptr(mp, m + 0x10), pak.ptr(mp, m + 0x20), pak.ptr(mp, m + 0x28)
            for k in range(u32(b, m + 0x30) if opt else 0):
                text = pak.ptr(opt[0], opt[1] + k * 8)
                if text:
                    mat['options'].add(pak.cstr(*text))
            for k in range(u32(b, m + 0x38) if tex else 0):
                slot, path = pak.ptr(tex[0], tex[1] + k * 40), pak.ptr(tex[0], tex[1] + k * 40 + 16)
                if slot and path:
                    key = pak.cstr(*path)
                    mat['textures'].append((pak.cstr(*slot).replace('g_tNdFetch', ''),
                                            key[:-4] if key.endswith('.ndb') else key))
            # One block per layer of the material, each sorted by name: the first block is the base.
            before, base = '', True
            for k in range(u32(b, m + 0x34) if par else 0):
                e = par[1] + k * 24
                name, value = pak.ptr(par[0], e), pak.ptr(par[0], e + 8)
                count = u32(pak.page_data[par[0]], e + 16)
                if not name:
                    continue
                text = pak.cstr(*name)
                base, before = base and text.lower() > before, text.lower()
                if value and 1 <= count <= 4 and (base or text not in ('g_colorBrightness1', 'g_colorTint1')):
                    mat['params'].setdefault(text, list(struct.unpack_from(f'<{count}f', pak.page_data[value[0]], value[1])))
            out[pak.cstr(*pak.ptr(mp, m))] = mat
    return out


class Skeleton:
    """JOINT_HIERARCHY: joint names, parents and the matrices of the pose the meshes were made in."""

    def __init__(self, pak, page, off):
        b, d = pak.page_data[page], off + 0x20
        n = u32(b, d + 4)
        self.pak, self.id = pak, u32(b, d + 0x30)
        np_, no = pak.ptr(page, d + 0x18)
        self.names = [pak.cstr(*pak.ptr(np_, no + i * 16 + 8)) for i in range(n)]
        end = d + u32(b, off + 16)
        base = b.find(SKELETON_MAGIC, d, end)
        while base >= 0 and u16(b, base + 0x0C) != n:           # (some have a second, reduced skeleton)
            base = b.find(SKELETON_MAGIC, base + 4, end)
        if base < 0:
            raise ValueError(f'{short(pak.source.path)}: skeleton data not found')
        full = np.tile(np.eye(4), (n, 1, 1))
        full[:, :3] = np.frombuffer(b, '<f4', n * 12, base + u32(b, base + 0x30)).reshape(n, 3, 4)
        self.bind = np.linalg.inv(full)
        sub = base + u32(b, base + 0x4C)
        self.parents = np.frombuffer(b, '<i4', n * 4, sub + u32(b, sub + 0x14)).reshape(n, 4)[:, 1].tolist()
        # Helper groups (elbow, knee, ...) have no parent, the game moves them. Here they follow the joint they sit on.
        self.guessed = []
        for i in range(1, n):
            if self.parents[i] < 0:
                self.parents[i] = int(np.abs(self.bind[:i, :3, 3] - self.bind[i, :3, 3]).max(1).argmin())
                self.guessed.append(i)


def model_skeletons(pak):
    """Ids of the skeletons a model's pieces were made for."""
    return list(dict.fromkeys(u32(pak.page_data[p], o + 0x28) for p, o, _ in pak.items_of('FOREGROUND_SECTION_2')))


def model_index(game):
    """{'skeletons': {id: pak}, 'models': {pak: [skeleton ids]}}, made once and kept like the list of textures."""
    def make():
        out = {'skeletons': {}, 'models': {}}
        for name in progress('Making the list of all models', sorted(n for n in game.files if n.endswith('.pak')
                                                                     and '/actor50/' in n)):
            pak = Pak(game.files[name])
            for p, o, _ in pak.items_of('JOINT_HIERARCHY'):
                out['skeletons'].setdefault(str(u32(pak.page_data[p], o + 0x50)), short(name))
            if pak.items_of('GEOMETRY_1'):
                out['models'][short(name)] = model_skeletons(pak)
        return out
    return cached(game, 'models.json', make)


def find_skeleton(game, pak):
    for wanted in model_skeletons(pak):
        where = model_index(game)['skeletons'].get(str(wanted))
        if where:
            p = Pak(game.file(where))
            for page, off, _ in p.items_of('JOINT_HIERARCHY'):
                if u32(p.page_data[page], off + 0x50) == wanted:
                    return Skeleton(p, page, off)
    return None


# The game's list of characters: compiled scripts, dc1/looks/*.bin. "00CD", at 0x14 u32 entries, u32 offset of the
# entries: u32 name hash, u32 type hash, u64 offset. A look: +0 name, +4 skeleton pak, +0x10 its parts (ptr to array of
# pointers, count), +0x20 the paks it loads (count, ptr to name hashes). A part: +4 name of a piece, +0x24 1 = hidden.
LOOK_TYPE = 0xA399FA92


def pak_stem(path):
    return re.sub(r'(-tstrm)?(\.pak)?$', '', path.rsplit('/', 1)[-1])


def read_looks(game):
    """{name: ([paks], {hashes of pieces that are hidden at first}, hash of its skeleton pak)}"""
    if '_looks' in _loaded:
        return _loaded['_looks']
    names = {name_hash(pak_stem(n)): pak_stem(n) for n in game.files if n.endswith('.pak')}
    out = _loaded['_looks'] = {}
    for path in sorted(n for n in game.files if '/dc1/looks/' in n):
        b = game.files[path].read(0, game.files[path].size)
        if b[:4] != b'00CD':
            continue
        count, entries = u32(b, 0x14), u32(b, 0x18)
        for i in range(count):
            name, kind, off = struct.unpack_from('<IIQ', b, entries + i * 16)
            if kind != LOOK_TYPE or name not in names:
                continue
            hidden, paks = set(), []
            parts, load = u64(b, off + 0x10), u64(b, off + 0x20)
            if parts:
                for k in range(u64(b, parts + 8)):
                    part = u64(b, u64(b, parts) + k * 8)
                    if u32(b, part + 0x24) & 1:
                        hidden.add(u32(b, part + 4))
            if load:
                paks = [names.get(u32(b, u64(b, load + 8) + k * 4)) for k in range(u64(b, load))]
            out.setdefault(names[name], ([p for p in paks if p], hidden, u32(b, off + 4)))
    return out


def follows(cloth, body):
    """Whether a skeleton of hair or clothes hangs on the body: it has copies of the body's joints (headb_hair_cloth)."""
    index = {n: i for i, n in enumerate(body.names)}
    for i, name in enumerate(cloth.names):
        words = name.split('_')
        for k in range(len(words) - 1, 0, -1):
            j = index.get('_'.join(words[:k]))
            if j and np.abs(cloth.bind[i][:3, 3] - body.bind[j][:3, 3]).max() < 0.02:
                return True
    return False


def character(game, name):
    """(paks, hidden pieces) of a character of the game, or None."""
    look, models = read_looks(game).get(name), model_index(game)['models']
    if not look or f'actor50/{name}-tstrm.pak' not in models:
        return None
    hidden = look[1]
    body = find_skeleton(game, Pak(game.file(f'actor50/{name}-tstrm.pak')))
    out = [name]
    for other in look[0]:
        path = f'actor50/{other}-tstrm.pak'
        if other in out or path not in models or name_hash(other) in hidden:
            continue
        sk = find_skeleton(game, Pak(game.file(path)))
        if body and sk and (sk.id == body.id or follows(sk, body)):      # (else a thing the character uses)
            out.append(other)
    return out, hidden


# Enemies and passers-by are put together from kits: a part is either one piece, or (+0x10: ptr to array of pointers, count)
# several parts. Flag 0x02000000 at +0x20: the game picks one of them, else all are shown. Few looks have a name that
# occurs anywhere in the game, the others are called after their file: hunters-03.
PICK_ONE = 0x02000000
WORDS = (('bandage', 'Bandage'), ('gore', 'Wounds'), ('damage', 'Wounds'), ('destroyed', 'Wounds'), ('head', 'Head'), ('hair', 'Hair'), ('beard', 'Beard'), ('helmet', 'Headgear'), ('hat', 'Headgear'), ('cap', 'Headgear'),
         ('beanie', 'Headgear'), ('mask', 'Mask'), ('gasmask', 'Mask'), ('goggles', 'Goggles'), ('glasses', 'Glasses'),
         ('jacket', 'Jacket'), ('coat', 'Coat'), ('shirt', 'Shirt'), ('vest', 'Vest'), ('torso', 'Torso'),
         ('legs', 'Legs'), ('pants', 'Trousers'), ('skirt', 'Skirt'), ('shoes', 'Shoes'), ('boots', 'Boots'),
         ('gloves', 'Gloves'), ('hands', 'Hands'), ('forearm', 'Forearms'), ('upperarm', 'Upper arms'), ('arms', 'Arms'),
         ('backpack', 'Backpack'), ('pack', 'Backpack'), ('holster', 'Holster'), ('scarf', 'Scarf'), ('armor', 'Armor'),
         ('flashlight', 'Flashlight'), ('body', 'Body'))
KINDS = {'player': '', 'buddies': '', 'npc-civilians-military': 'Civilian, military city',
         'npc-civilians-slums': 'Civilian, slums', 'npc-civilians-hometown': 'Civilian, hometown', 'npc-military': 'Soldier',
         'npc-hunters': 'Hunter', 'npc-hunters-net': 'Hunter, multiplayer', 'npc-tommys-crew': "Tommy's crew",
         'npc-fireflies': 'Firefly', 'npc-marauders': 'Marauder', 'npc-roberts': "Robert's men", 'npc-cannibals': 'Cannibal',
         'npc-cannibals-winter': 'Cannibal, winter', 'npc-infected-clicker': 'Clicker', 'npc-infected-runner': 'Runner',
         'npc-infected-stalker': 'Stalker', 'npc-infected-bloater': 'Bloater', 'npc-infected-hometown': 'Infected, hometown',
         'npc-infected-runner-winter': 'Runner, winter', 'npc-infected-clicker-winter': 'Clicker, winter',
         'npc-infected-runner-dlc': 'Runner, Left Behind', 'player-dlc': '', 'buddies-dlc': ''}
SPOKEN = {'npc': 'NPC', 'sub': 'water', 'hud': 'HUD', 'inf': 'infected', 'mil': 'military', 'hun': 'hunter', 't1': 'T1', 'fem': 'female'}


def pretty(name):
    """ellie-winter-snow -> Ellie, winter snow"""
    words = [SPOKEN.get(w, re.sub(r'(?<=[a-z])(?=\d+$)', ' ', w)) for w in name.split('-') if w]
    if words[0] == 'young' and len(words) > 1:
        words[:2] = [f'Young {words[1].capitalize()}']
    return words[0][:1].upper() + words[0][1:] + (', ' + ' '.join(words[1:]) if words[1:] else '')


def label_of(pieces):
    """What the pieces are, from their names: Head, Jacket ..."""
    for word, label in WORDS:
        if pieces and re.search(rf'(^|-){word}s?(-|$)', pieces[0]):
            return label
    return ''


def piece_names(pak):
    """The pieces of a model that can be seen, without the simpler versions for far away."""
    names = dict.fromkeys(m.piece for m in read_submeshes(pak) if SHADOW not in m.material)
    return [n for n in names if not re.search(r'-lod\d$', n) or len(names) == 1]


def cast(game):
    """{'models': {pak name: {'path', 'pieces'}}, 'characters': [{'id', 'title', 'kind', 'human', 'tree'}]}

    A tree is [pak name, piece], or [pak name, piece, 1] when the game hides it at first, or {'all': [trees]}, or
    {'one': [trees]} of which the game picks one."""
    def make():
        models, where = {}, {}
        for path in progress('Making the list of all characters', sorted(model_index(game)['models'])):
            stem = pak_stem(path)
            models[stem] = {'path': path, 'pieces': piece_names(Pak(game.file(path)))}
            for piece in models[stem]['pieces']:
                where.setdefault(name_hash(piece), []).append((stem, piece))
        words = {}
        scripts = {n: game.files[n].read(0, game.files[n].size) for n in game.files if '/dc1/' in n}
        for text in {t for b in scripts.values() for t in re.findall(rb'[a-z0-9][a-z0-9.\-]{2,60}', b)} | \
                {pak_stem(n).encode() for n in game.files if n.endswith('.pak')}:
            words.setdefault(name_hash(text.decode()), text.decode())
        out, known, seen = [], read_looks(game), set()
        stems = {name_hash(pak_stem(n)): n for n in game.files if '/actor50/' in n and n.endswith('.pak')}
        people = {}

        def person(skeleton):
            if skeleton not in people:
                bones = set()
                if skeleton in stems:
                    pak = Pak(game.files[stems[skeleton]])
                    for page, off, _ in pak.items_of('JOINT_HIERARCHY'):
                        bones |= set(Skeleton(pak, page, off).names)
                people[skeleton] = {'headb', 'l_upper_leg'} <= bones
            return people[skeleton]
        for name in known:
            whole = character(game, name)
            if whole:
                parts = [[p, piece, 1] if name_hash(piece) in whole[1] else [p, piece] for p in whole[0]
                         for piece in models[p]['pieces']]
                out.append({'id': name, 'title': pretty(name), 'kind': 'named', 'human': person(known[name][2]),
                            'tree': {'all': [{'all': [x]} for x in parts]}})
                seen.add(name)

        def node(b, o, paks, depth=0):
            if not o or o + 0x30 > len(b) or depth > 9:
                return None
            piece, many = u32(b, o + 4), u64(b, o + 0x10)
            if piece:
                found = where.get(piece, [])
                best = next((f for f in found if name_hash(f[0]) in paks), found[0] if found else None)
                return best and [*best] + ([1] if u32(b, o + 0x24) & 1 else [])
            if not many or many + 16 > len(b):
                return None
            at, count = u64(b, many), u64(b, many + 8)
            if count > 200 or at + 8 * count > len(b):
                return None
            kids = [node(b, u64(b, at + 8 * k), paks, depth + 1) for k in range(count)]
            one = u32(b, o + 0x20) & PICK_ONE
            flat = []
            for k in [k for k in kids if k]:             # (a choice in a choice, a group in a group: the same thing)
                same = isinstance(k, dict) and k.get('one' if one else 'all')
                for x in same or [k]:
                    if x not in flat:
                        flat.append(x)
            return (flat[0] if len(flat) == 1 and one else {'one' if one else 'all': flat}) if flat else None
        trees = {json.dumps(c['tree']) for c in out}
        for path in sorted(n for n in scripts if '/dc1/looks/' in n and scripts[n][:4] == b'00CD'):
            b, kind, number = scripts[path], os.path.basename(path)[:-4].replace('looks-', ''), 0
            for i in range(u32(b, 0x14)):
                name, what, o = struct.unpack_from('<IIQ', b, u32(b, 0x18) + i * 16)
                if what != LOOK_TYPE:
                    continue
                number += 1
                title = words.get(name, '')
                parts, load = u64(b, o + 0x10), u64(b, o + 0x20)
                if title and title in seen or not parts or kind == 'weapons' and not title:
                    continue
                paks = {u32(b, u64(b, load + 8) + k * 4) for k in range(u64(b, load))} if load else set()
                kids = [node(b, u64(b, u64(b, parts) + 8 * k), paks) for k in range(u64(b, parts + 8))]
                tree = {'all': [k if isinstance(k, dict) else {'all': [k]} for k in kids if k]}
                if not chosen(tree) or json.dumps(tree) in trees:
                    continue
                trees.add(json.dumps(tree))
                seen.add(title)
                called = kind.replace('npc-', '')
                spoken = f'{KINDS.get(kind, pretty(called))} {number}' if kind.startswith('npc-') else \
                    f'{pretty(chosen(tree)[0][0])} ({number})'
                out.append({'id': title or f'{called}-{number:02}', 'kind': kind, 'tree': tree,
                            'title': pretty(title) if title else spoken,
                            'human': person(u32(b, o + 4))})
        first = ['joel', 'ellie', 'tess', 'tommy', 'sarah', 'young', 'riley', 'bill', 'henry', 'sam', 'marlene', 'maria', 'david']
        rank = {k: i for i, k in enumerate(['named', 'player', 'buddies', *KINDS])}

        def order(c):
            who = c['id'].split('-')[0]
            return (rank.get(c['kind'], 99) if who not in first else 0, first.index(who) if who in first else 99, c['id'])
        return {'models': models, 'characters': sorted(out, key=order)}
    return cached(game, 'cast.json', make)


def look_rows(tree, choice={}, path=''):
    """What there is to choose in a tree: [{'key', 'options', 'now' (-1: nothing), 'label', 'pieces': [[pak, piece]]}].
    `choice` holds the numbers that differ from what the game shows first, by key."""
    def first(t):
        if isinstance(t, list):
            return [t[:2]]
        return first(t['one'][0]) if 'one' in t else [x for k in t['all'] for x in first(k)]

    def row(key, options, now, pieces):
        names = [p[1] for p in pieces]
        return {'key': key, 'options': options, 'now': now, 'label': label_of(names), 'pieces': pieces}

    def group(kids, key, out):
        for i, kid in enumerate(kids):
            if isinstance(kid, dict):
                out += look_rows(kid, choice, f'{key}{i}/')
        return out

    def leaves(kids, hidden):
        return [k[:2] for k in kids if isinstance(k, list) and (len(k) > 2) == hidden]

    def hidden_row(kids, key):
        pieces = leaves(kids, True)
        return [row(key + 'hidden', 1, choice.get(key + 'hidden', -1), pieces)] if pieces else []
    if isinstance(tree, list):
        tree = {'all': [tree]}
    if 'all' in tree:
        shown = leaves(tree['all'], False)
        out = [row(path, 1, choice.get(path, 0), shown)] if shown else []
        return group(tree['all'], path, out + hidden_row(tree['all'], path))
    now = min(choice.get(path, 0), len(tree['one']) - 1)
    kid = tree['one'][max(now, 0)]
    if now < 0:
        return [row(path, len(tree['one']), -1, first(kid))]
    kids = kid['all'] if isinstance(kid, dict) and 'all' in kid else [kid]
    return group(kids, f'{path}{now}/', [row(path, len(tree['one']), now, leaves(kids, False))] + hidden_row(kids, f'{path}{now}/'))


def chosen(tree, choice={}):
    """[[pak name, piece], ...] that are shown."""
    out = []
    for r in look_rows(tree, choice):
        out += [p for p in r['pieces'] if r['now'] >= 0 and p not in out]
    return out


class Glb:
    def __init__(self):
        self.bin = bytearray()
        self.doc = {'asset': {'version': '2.0', 'generator': 'tlmt'}, 'scene': 0, 'scenes': [{'nodes': []}], 'nodes': [],
                    'meshes': [], 'accessors': [], 'bufferViews': [], 'materials': [], 'textures': [], 'images': [],
                    'samplers': [{'magFilter': 9729, 'minFilter': 9987, 'wrapS': 10497, 'wrapT': 10497}]}

    def view(self, data, target=None):
        self.bin += b'\0' * (-len(self.bin) % 4)
        v = {'buffer': 0, 'byteOffset': len(self.bin), 'byteLength': len(data)}
        if target:
            v['target'] = target
        self.bin += data
        self.doc['bufferViews'].append(v)
        return len(self.doc['bufferViews']) - 1

    def accessor(self, a, kind, target=None, limits=False):
        comp = 5126 if a.dtype.kind == 'f' else {1: 5121, 2: 5123, 4: 5125}[a.dtype.itemsize]
        acc = {'bufferView': self.view(np.ascontiguousarray(a).tobytes(), target), 'componentType': comp,
               'count': len(a), 'type': kind}
        if limits:
            acc['min'], acc['max'] = [float(x) for x in a.min(0)], [float(x) for x in a.max(0)]
        self.doc['accessors'].append(acc)
        return len(self.doc['accessors']) - 1

    def image(self, im, name):
        buf = io.BytesIO()
        im.save(buf, 'PNG', compress_level=4)
        self.doc['images'].append({'bufferView': self.view(buf.getvalue()), 'mimeType': 'image/png', 'name': name})
        self.doc['textures'].append({'sampler': 0, 'source': len(self.doc['images']) - 1})
        return len(self.doc['textures']) - 1

    def save(self, path):
        self.bin += b'\0' * (-len(self.bin) % 4)
        doc = {k: v for k, v in self.doc.items() if v != []}
        doc['buffers'] = [{'byteLength': len(self.bin)}]
        js = json.dumps(doc, separators=(',', ':')).encode()
        js += b' ' * (-len(js) % 4)
        with open(path, 'wb') as f:
            f.write(struct.pack('<4sIIII', b'glTF', 2, 28 + len(js) + len(self.bin), len(js), 0x4E4F534A) + js)
            f.write(struct.pack('<II', len(self.bin), 0x004E4942) + self.bin)


def quaternion(m):
    """Rotation matrix -> x, y, z, w."""
    k = np.array([[m[0, 0] - m[1, 1] - m[2, 2], 0, 0, 0], [m[0, 1] + m[1, 0], m[1, 1] - m[0, 0] - m[2, 2], 0, 0],
                  [m[0, 2] + m[2, 0], m[1, 2] + m[2, 1], m[2, 2] - m[0, 0] - m[1, 1], 0],
                  [m[2, 1] - m[1, 2], m[0, 2] - m[2, 0], m[1, 0] - m[0, 1], m[0, 0] + m[1, 1] + m[2, 2]]]) / 3
    w, v = np.linalg.eigh(k)
    q = v[:, np.argmax(w)]
    return q if q[3] >= 0 else -q


class Rig:
    """One armature out of the body's skeleton and those of hair and clothes."""

    def __init__(self):
        self.names, self.bind, self.parents, self.first, self.guessed = [], [], [], {}, 0

    def add(self, sk):
        if sk.id in self.first:
            return self.first[sk.id]
        first, body = len(self.names), list(enumerate(self.names))
        hips = self.names.index('pelvis') if 'pelvis' in self.names else 0
        # Joints of hair and clothes that copy one of the body (headb_hair_cloth: headb) follow that one.
        copies = {}
        for i, name in enumerate(sk.names):
            same = [(len(n), j) for j, n in body if (name == n or name.startswith(n + '_'))
                    and np.abs(self.bind[j][:3, 3] - sk.bind[i][:3, 3]).max() < 0.02]
            if same:
                copies[i] = max(same)[1]
        for i, name in enumerate(sk.names):
            parent = first + sk.parents[i] if sk.parents[i] >= 0 else -1
            if i in copies:
                parent = copies[i]
            elif body and (sk.parents[i] <= 0 or sk.parents[i] in sk.guessed):
                # Free joints, moved by the cloth simulation: with the nearest body joint this part hangs on.
                near = sorted((np.abs(sk.bind[c][:3, 3] - sk.bind[i][:3, 3]).max(), c) for c in copies if c)
                parent = copies[near[0][1]] if near else hips
            self.names.append(name if name not in self.names else f'{name}.{first}')
            self.bind.append(sk.bind[i])
            self.parents.append(parent)
        self.guessed += len(sk.guessed)
        self.first[sk.id] = first
        return first

    def write(self, g, name):
        base = len(g.doc['nodes'])
        for i, joint in enumerate(self.names):
            p = self.parents[i]
            m = self.bind[i] if p < 0 else np.linalg.inv(self.bind[p]) @ self.bind[i]
            u, _, vt = np.linalg.svd(m[:3, :3])
            node = {'name': joint, 'translation': [float(x) for x in m[:3, 3]],
                    'rotation': [float(x) for x in quaternion(u @ vt)]}
            kids = [base + j for j, q in enumerate(self.parents) if q == i]
            if kids:
                node['children'] = kids
            g.doc['nodes'].append(node)
        inv = np.linalg.inv(np.array(self.bind)).transpose(0, 2, 1).astype('<f4')
        inv[:, :, 3] = [0, 0, 0, 1]
        g.doc['nodes'].append({'name': name, 'children': [base + i for i, p in enumerate(self.parents) if p < 0]})
        arm = len(g.doc['nodes']) - 1
        g.doc['scenes'][0]['nodes'].append(arm)
        g.doc['skins'] = [{'name': name, 'inverseBindMatrices': g.accessor(inv.reshape(-1, 16), 'MAT4'),
                           'joints': [base + i for i in range(len(self.names))]}]
        return arm


def largest_mip(tex, limit):
    """The largest mip not above `limit` pixels, as a Pillow image."""
    for (w, h, *_), data in zip(levels(tex), linear(tex)[0]):
        if max(w, h) <= limit:
            break
    return picture(tex.fmt, w, h, data)


def texture_name(key):
    return re.sub(r'[^\w.-]', '_', art_path(key).rsplit('/', 1)[-1].rsplit('.', 1)[0])


def uv_mapping(mat, what, uv_sets):
    """(number of the UV set, scale) the shader takes for a texture: UV 1, unless an option says so."""
    opt = mat['options']
    n = next((k for k in (2, 3, 4) if f'{what}_USE_UV{k}' in opt), 1)
    number = next((k for k in (1, 2) if f'UV_{n}_USE_SET_{k}' in opt), 0)
    scale = mat['params'].get(f'g_uvScale{n}') if f'UV_{n}_APPLY_SCALE' in opt else None
    return min(number, max(0, uv_sets - 1)), [scale[0], scale[1] if len(scale) > 1 else scale[0]] if scale else [1, 1]


def cutout(mat):
    """From which alpha on a material is solid; None for real see-through ones like glass. Blender does not sort the faces of
    those by depth, so clothes with frayed edges must not be one of them."""
    if any(s == 'HairAlphaMap' for s, _ in mat['textures']):
        return 0.3
    if 'TRANSPARENCY_ALPHA_BLEND' in mat['options']:
        return None
    value = (mat['params'].get('g_cutoffThreshold') or [0.5])[0] if 'TRANSPARENCY_CUTOFF_THRESHOLD' in mat['options'] else 0.5
    return round(min(0.95, max(0.02, value)), 3)


def write_material(g, name, mat, load, limit, cache, uv_sets):
    from PIL import Image

    def find(slots):
        return next((key for slot, key in mat['textures'] if slot in slots), None)
    pbr = {'metallicFactor': 0, 'roughnessFactor': 0.7}
    out = {'name': name.split(',')[0].split('/')[-1].replace(':default', ''), 'pbrMetallicRoughness': pbr,
           'doubleSided': True, 'extras': {'tlou_material': name, 'params': mat['params'], 'options': sorted(mat['options']),
                                           'textures': {s: texture_name(k) for s, k in mat['textures']}}}
    color, alpha, normal = find(COLOR_SLOTS), find(ALPHA_SLOTS), find(NORMAL_SLOTS)

    def mapped(index, what):
        number, scale = uv_mapping(mat, what, uv_sets)
        ref = {'index': index, 'texCoord': number}
        if scale != [1, 1]:
            ref['extensions'] = {'KHR_texture_transform': {'scale': scale}}
            g.doc.setdefault('extensionsUsed', ['KHR_texture_transform'])
        return ref
    if color or alpha:
        if (color, alpha) not in cache:
            im = load(color, limit) if color else None
            a = load(alpha, limit) if alpha else None
            if a is not None:
                a = a.convert('RGB').getchannel(1)
                im = im.convert('RGB') if im is not None else Image.new('RGB', a.size, (128, 128, 128))
                size = max(im.size, a.size)
                im, a = im.resize(size), a.resize(size)
                im.putalpha(a)
            elif im is not None:
                im = im.convert('RGB')
            label = texture_name(color or alpha) + ('_with-alpha' if a is not None else '')
            cache[color, alpha] = g.image(im, label) if im is not None else None
        if cache[color, alpha] is not None:
            pbr['baseColorTexture'] = mapped(cache[color, alpha], 'COLOR_1_COLOR_MAP' if color else 'TRANSPARENCY')
        if alpha:
            cut = cutout(mat)
            out.update({'alphaMode': 'BLEND'} if cut is None else {'alphaMode': 'MASK', 'alphaCutoff': cut})
    # The shader multiplies the colour by these; glTF allows at most 1.
    tint = mat['params'].get('g_colorTint1') or [1, 1, 1]
    bright = (mat['params'].get('g_colorBrightness1') or [1])[0]
    factor = [min(1.0, max(0.0, c * bright)) for c in tint[:3]]
    if len(factor) == 3 and factor != [1, 1, 1]:
        pbr['baseColorFactor'] = factor + [1.0]
    if normal:
        if normal not in cache:
            im = load(normal, limit)
            if im is not None:                                  # the game's maps have green down, glTF wants it up
                r, gr, b = im.convert('RGB').split()
                im = Image.merge('RGB', (r, gr.point(lambda v: 255 - v), b))
            cache[normal] = g.image(im, texture_name(normal) + '_gl') if im is not None else None
        if cache[normal] is not None:
            out['normalTexture'] = mapped(cache[normal], 'NORMAL_1_NORMAL_MAP')
    g.doc['materials'].append(out)
    return len(g.doc['materials']) - 1


def cmd_looks(game, args):
    found = 0
    for name in sorted(read_looks(game)):
        if args.text.lower() in name.lower() and f'actor50/{name}-tstrm.pak' in model_index(game)['models']:
            print(f'  {name}: ' + ', '.join(character(game, name)[0]))
            found += 1
    for c in cast(game)['characters']:
        if c['kind'] != 'named' and args.text.lower() in f'{c["id"]} {c["title"]}'.lower():
            print(f'  {c["id"]}: ' + ', '.join(dict.fromkeys(p for p, _ in chosen(c['tree']))))
            found += 1
    print(f'{found} characters')


def cmd_export_mesh(game, args):
    if not args.no_tex:
        try:
            import PIL  # noqa: F401
        except ImportError:
            sys.exit('Textures need Pillow: pip install pillow (or --no-tex)')
    stem = pak_stem(args.model.replace('\\', '/'))
    whole = None if args.alone or '.pak' in args.model else character(game, stem)
    names, hidden = whole or ([args.model], set())
    only = {}                                            # pak name -> pieces, for paks of which not all is wanted
    for text in args.piece:
        base, _, piece = text.partition(':')
        only.setdefault(base, set()).add(piece)
    look = next((c for c in cast(game)['characters'] if c['id'] == stem), None) \
        if not whole and not args.alone and '.pak' not in args.model and not game.match(args.model) else None
    if look:                                             # (put together from kits: what the game would pick first)
        names = []
        for base, piece in chosen(look['tree']):
            only.setdefault(base, set()).add(piece)
            names += [base] if base not in names else []
        print(f'{look["title"]}: ' + ', '.join(names))
    paks = [game.pak(n) for n in names + args.with_pak]
    if whole:
        print(f'{stem}: ' + ', '.join(names) + ('' if len(names) == 1 else '   (--alone: only the first)'))
    g, rig, parts = Glb(), Rig(), []
    for pak in paks:
        base = pak_stem(pak.source.path)
        if not pak.items_of('GEOMETRY_1'):
            sys.exit(f'{short(pak.source.path)} has no model of this kind.')
        sk = find_skeleton(game, pak)
        if sk is None:
            print(f'  {base}: no skeleton in the game files, exported without bones')
        parts.append((pak, base, rig.add(sk) if sk else None))
    arm = rig.write(g, stem + '_rig') if rig.names else None
    materials, cache, nodes, left_out = {}, {}, [], set()
    vertices = triangles = 0
    for pak, base, first in parts:
        described = read_materials(pak)
        resident = {t.key: t for t in pak.textures()}

        def load(key, limit):
            t = resident.get(key)
            return largest_mip(game.full_size(t)[0], limit) if t and t.faces == 1 and t.fmt in FORMATS else None
        for m in read_submeshes(pak):
            if SHADOW in m.material and not args.shadow:
                continue
            if base in only:
                if m.piece not in only[base]:
                    continue
            elif name_hash(m.piece) in hidden and not args.all_pieces:
                left_out.add(m.piece)
                continue
            s = m.streams
            attr = {'POSITION': g.accessor(s[SEM_POS], 'VEC3', 34962, True)}
            if SEM_NORMAL in s:
                n = s[SEM_NORMAL]
                attr['NORMAL'] = g.accessor((n / np.maximum(np.linalg.norm(n, axis=1, keepdims=True), 1e-9)).astype('<f4'),
                                            'VEC3', 34962)
            if SEM_TANGENT in s:
                t = s[SEM_TANGENT].copy()
                t[:, :3] /= np.maximum(np.linalg.norm(t[:, :3], axis=1, keepdims=True), 1e-9)
                attr['TANGENT'] = g.accessor(t, 'VEC4', 34962)
            uvs = [x for x in UV_SEMANTICS if x in s]
            for k, sem in enumerate(uvs):
                attr[f'TEXCOORD_{k}'] = g.accessor(s[sem], 'VEC2', 34962)
            skinned = m.skin is not None and first is not None
            if skinned:
                counts, joints, weights = m.skin
                width = -(-int(counts.max()) // 4) * 4
                row = np.repeat(np.arange(m.vertices), counts)
                col = np.arange(len(joints)) - np.repeat(np.cumsum(counts.astype(np.int64)) - counts, counts)
                J, W = np.zeros((m.vertices, width), '<u2'), np.zeros((m.vertices, width), '<f4')
                J[row, col], W[row, col] = joints + first, weights
                W /= W.sum(1, keepdims=True)
                for k in range(width // 4):
                    attr[f'JOINTS_{k}'] = g.accessor(J[:, k * 4:k * 4 + 4], 'VEC4', 34962)
                    attr[f'WEIGHTS_{k}'] = g.accessor(W[:, k * 4:k * 4 + 4], 'VEC4', 34962)
            # The game's own vertex number: an edited mesh can be matched back to the pak with it.
            attr['_TLMT_VID'] = g.accessor(np.arange(m.vertices, dtype='<f4'), 'SCALAR', 34962)
            if (m.material, len(uvs)) not in materials:
                info = described.get(m.material, {'textures': [], 'params': {}, 'options': set()})
                if args.no_tex:
                    info = dict(info, textures=[])
                materials[m.material, len(uvs)] = write_material(g, m.material, info, load, args.tex_size, cache, len(uvs))
            name = f'{base}.{m.short}.{m.index}'
            g.doc['meshes'].append({'name': name, 'primitives': [{
                'attributes': attr, 'indices': g.accessor(m.tris, 'SCALAR', 34963), 
                'material': materials[m.material, len(uvs)]}],
                'extras': {'tlou_pak': short(pak.source.path), 'tlou_submesh': m.index, 'tlou_name': m.name, 'tlou_uvs': uvs}})
            node = {'name': name, 'mesh': len(g.doc['meshes']) - 1}
            if skinned:
                node['skin'] = 0
            g.doc['nodes'].append(node)
            nodes.append(len(g.doc['nodes']) - 1)
            vertices, triangles = vertices + m.vertices, triangles + m.indices // 3
            print(f'  {name}: {m.vertices} vertices, {m.indices // 3} triangles')
    if arm is not None:
        g.doc['nodes'][arm]['children'] += nodes
    else:
        g.doc['scenes'][0]['nodes'] += nodes
    out = args.out or os.path.join(DATA, 'models', stem + '.glb')
    os.makedirs(os.path.dirname(os.path.abspath(out)), exist_ok=True)
    g.save(out)
    print(f'{os.path.abspath(out)}: {len(nodes)} meshes, {vertices} vertices, {triangles} triangles, {len(rig.names)} bones, '
          f'{len(g.doc["images"])} textures, {os.path.getsize(out) / 1e6:.1f} MB')
    if left_out:
        print(f'  Left out, because the game hides them at first: {", ".join(sorted(left_out))}  (--all-pieces adds them)')


# ---- the images of a .glb --------------------------------------------------------------------------------------------
# A game object has one material with one set of textures. When the object in the .glb shows other images, or several
# materials were joined into it, their images are put together on one sheet that takes the place of the game's texture.

SHINE_SLOTS = ('Mask4Map', 'Color4Map')
SHINE_GREY = 24                                          # a new character shines like cloth: a little, everywhere


class Picture:
    """An image for a texture that is not a file."""

    def __init__(self, image, label):
        self.image, self.label = image, label


class GlbMaterials:
    """Materials and images of a .glb."""

    def __init__(self, doc, blob):
        self.doc, self.blob, self.images = doc, blob, {}
        self.looks = [self.look(m) for m in doc.get('materials', [])]

    def reference(self, ref):
        """(image number, UV set, (offset, turn, scale), how it repeats) of a texture reference."""
        if not ref:
            return None
        t = self.doc['textures'][ref['index']]
        source = t.get('source', next((e['source'] for e in t.get('extensions', {}).values() if 'source' in e), None))
        if source is None:
            return None
        move = ref.get('extensions', {}).get('KHR_texture_transform', {})
        sampler = self.doc['samplers'][t['sampler']] if 'sampler' in t else {}
        return source, move.get('texCoord', ref.get('texCoord', 0)), \
            (tuple(move.get('offset', (0, 0))), move.get('rotation', 0), tuple(move.get('scale', (1, 1)))), \
            (sampler.get('wrapS', 10497), sampler.get('wrapT', 10497))

    def look(self, m):
        pbr = m.get('pbrMetallicRoughness', {})
        return {'name': re.sub(r'\.\d{3}$', '', m.get('name', '')), 'color': self.reference(pbr.get('baseColorTexture')),
                'normal': self.reference(m.get('normalTexture')), 'factor': tuple(pbr.get('baseColorFactor', (1, 1, 1, 1))[:3]),
                'bump': (m.get('normalTexture') or {}).get('scale', 1), 'clear': m.get('alphaMode', 'OPAQUE') != 'OPAQUE'}

    def name(self, number):
        return self.doc['images'][number].get('name') or f'image {number}'

    def image(self, number):
        from PIL import Image
        if number not in self.images:
            info = self.doc['images'][number]
            if 'bufferView' not in info:
                raise Stop(f'The image "{self.name(number)}" is not inside the .glb.',
                           'In Blender: File > Export > glTF 2.0, set Format to "glTF Binary (.glb)" and export again.')
            v = self.doc['bufferViews'][info['bufferView']]
            at = v.get('byteOffset', 0)
            try:
                im = Image.open(io.BytesIO(self.blob[at:at + v['byteLength']]))
                im.load()
            except (OSError, ValueError):
                raise Stop(f'The image "{self.name(number)}" in the .glb cannot be read.',
                           'In Blender: open it in the Image Editor and save it as PNG (Image > Save As).',
                           'Export again with Data > Material > Images set to "Automatic".') from None
            self.images[number] = im.convert('RGBA')
        return self.images[number]


def transformed(uv, move):
    (ox, oy), turn, (sx, sy) = move
    c, s = np.cos(turn), np.sin(turn)
    x, y = uv[:, 0] * sx, uv[:, 1] * sy
    return np.stack([c * x + s * y + ox, -s * x + c * y + oy], 1)


def game_look(mat):
    """What a game material shows: {'color', 'alpha', 'normal', 'shine': (slot, key)}, and its tint."""
    def find(slots):
        return next(((s, key) for s, key in mat['textures'] if s in slots), None)
    tint, bright = mat['params'].get('g_colorTint1') or [1, 1, 1], (mat['params'].get('g_colorBrightness1') or [1])[0]
    return {'color': find(COLOR_SLOTS), 'alpha': find(ALPHA_SLOTS), 'normal': find(NORMAL_SLOTS), 'shine': find(SHINE_SLOTS)}, \
        tuple(min(1.0, max(0.0, c * bright)) for c in (tint + [1, 1])[:3])


def users_of(game, key):
    """The models and levels that have a texture."""
    entry = texture_index(game).get(key)
    return {pak_stem(p) for p in [entry[4]] + entry[5] if not p.startswith('texturedict1/')} if entry else set()


def may_write(game, key, stem):
    """Whether a normal or shine map may be replaced: not when it is one for everybody, like default-spec-mask."""
    return not texture_name(key).startswith('default') and len(strangers(game, key, stem)) <= 8


def strangers(game, key, stem):
    """Those of them that belong to somebody else."""
    return sorted(u for u in users_of(game, key) if u.split('-')[0] != stem.split('-')[0])


def looked_up(image, wrap, x0, x1, y0, y1):
    """A piece of an image, in pixels; beyond its edge it goes on as the sampler of the .glb says."""
    def index(a, b, n, how):
        i = np.arange(a, b)
        if how == 33071:                                 # CLAMP_TO_EDGE
            return np.clip(i, 0, n - 1)
        if how == 33648:                                 # MIRRORED_REPEAT
            return np.where(i // n % 2, n - 1 - i % n, i % n)
        return i % n
    return image[index(y0, y1, image.shape[0], wrap[1])][:, index(x0, x1, image.shape[1], wrap[0])]


def packed(sizes, W, H):
    """Places for rectangles in a sheet (best short side fit), or None when they do not go in."""
    free, out = [(0, 0, W, H)], [None] * len(sizes)
    for i in sorted(range(len(sizes)), key=lambda i: (-max(sizes[i]), -min(sizes[i]))):
        w, h = sizes[i]
        fit = [(min(f[2] - w, f[3] - h), max(f[2] - w, f[3] - h), f[1], f[0]) for f in free if f[2] >= w and f[3] >= h]
        if not fit:
            return None
        _, _, y, x = min(fit)
        out[i], left = (x, y), []
        for fx, fy, fw, fh in free:
            if x >= fx + fw or x + w <= fx or y >= fy + fh or y + h <= fy:
                left.append((fx, fy, fw, fh))
                continue
            left += [r for r in ((fx, fy, x - fx, fh), (x + w, fy, fx + fw - x - w, fh), (fx, fy, fw, y - fy),
                                 (fx, y + h, fw, fy + fh - y - h)) if r[2] > 0 and r[3] > 0]
        left = list(dict.fromkeys(left))
        free = [r for r in left if not any(q != r and q[0] <= r[0] and q[1] <= r[1] and q[0] + q[2] >= r[0] + r[2]
                                           and q[1] + q[3] >= r[1] + r[3] for q in left)]
    return out


def joined_sheet(glb, cells, area, W, H, k, see_through, adjusted):
    """Puts the images of several materials on one sheet: only the part of each that lies on the model, not distorted, and
    with more pixels for what covers more of the model. Changes the UVs ('corners') of the members."""
    from PIL import Image
    pad, spots = max(8, 4 * k), np.array([(i, j, 6 - i - j) for i in range(7) for j in range(7 - i)]) / 6
    for c, (v, _, places) in enumerate(cells):
        ref = v['color'] or v['normal']
        v['size'] = v['window'] = None
        if v['clear'] and v['color']:                    # (faces where the image is empty show nothing: they go)
            a = np.asarray(glb.image(v['color'][0]))[..., 3]
            for n, (x, faces) in enumerate(places):
                at = np.floor(np.einsum('sk,fkc->fsc', spots, x['corners'][faces]) * (a.shape[1], a.shape[0])).astype(int)
                wrap, gone = v['color'][3], np.ones(at.shape[:2], bool)
                for s in range(at.shape[1]):
                    px = [np.clip(at[:, s, d], 0, a.shape[1 - d] - 1) if wrap[d] == 33071 else at[:, s, d] % a.shape[1 - d] for d in (0, 1)]
                    gone[:, s] = a[px[1], px[0]] < 26
                gone = gone.all(1)
                x.setdefault('gone', np.zeros(len(x['faces']), bool))[faces] = gone
                places[n] = (x, faces[~gone])
        faces = sum(len(f) for _, f in places)
        if not faces:
            print(f'  "{v["name"]}" shows nothing on the model, its images are left out')
            continue
        if not ref:
            v['size'] = (16, 16)
            continue
        base = np.array([glb.image(r[0]).size for r in (v['color'], v['normal']) if r]).max(0)
        every = np.concatenate([x['corners'][f] for x, f in places])
        lo, hi = np.zeros(2), np.ones(2)
        for d in (0, 1):
            uv, e = every[..., d], 1e-3
            if ref[3][d] != 33071:                       # repeats: to where the image lies, all at once or face by face
                turn = 2 if ref[3][d] == 33648 else 1
                shift = np.floor((uv.min() + e) / turn) * turn
                each = np.floor((uv.min(1) + e) / turn) * turn
                if np.ptp(uv) > 1 + 2 * e and np.ptp(uv - each[:, None]) < np.ptp(uv):
                    shift, uv = None, uv - each[:, None]
                else:
                    uv = uv - shift
                at = 0
                for x, f in places:
                    x['corners'][f, :, d] -= shift if shift is not None else each[at:at + len(f), None]
                    at += len(f)
            lo[d], hi[d] = uv.min(), uv.max()
        first, last = np.floor(lo * base + 1e-3).astype(int), np.ceil(hi * base - 1e-3).astype(int)
        last = np.maximum(last, first + 1)
        v['window'], v['base'], v['size'] = (first, last), base, tuple(int(q) for q in last - first)
    shown = [c for c, x in enumerate(cells) if x[0]['size']]
    total = sum(area.values()) or 1

    def sizes(level):
        out = []
        for c in shown:
            v = cells[c][0]
            w, h = v['size']
            more = 1.4 if re.search(r'face|head|eye(?!l|b)', v['name'], re.I) else 1
            f = min(1, level * more * max(area[c] / total, 1e-4) ** 0.35 / (w * h) ** .5) if v['window'] else 1
            out.append((max(4, round(w * f)) + 2 * pad, max(4, round(h * f)) + 2 * pad))
        return out
    low, high = 0.0, float(64 * max(W, H))
    if packed(sizes(high), W, H):
        low = high
    for _ in range(18):
        middle = (low * high) ** .5 if low > 1 else high / 8
        if packed(sizes(middle), W, H):
            low = middle
        else:
            high = middle
        if high / max(low, 1) < 1.01:
            break
    final = sizes(low)
    spot = packed(final, W, H)
    if not spot:
        raise Stop(f'{len(shown)} different materials are too many for one object.', 'In Blender: Material tab, give parts that look alike '
                   'the same material, or join some of the parts into another object of the game.', EXPORT)
    color, alpha = np.zeros((H, W, 3), np.uint8), np.full((H, W), 255, np.uint8)
    normal, filled = np.full((H, W, 3), (128, 128, 255), np.uint8), []

    def scaled(a, size):
        """(channel by channel: Pillow would darken colours where the image is see-through)"""
        if (a.shape[1], a.shape[0]) == size:
            return a
        return np.stack([np.asarray(Image.fromarray(np.ascontiguousarray(a[..., i])).resize(size, Image.LANCZOS))
                         for i in range(a.shape[2])], -1)
    for c, (x0, y0), (w, h) in zip(shown, spot, final):
        v, tint, places = cells[c]
        iw, ih, edge = w - 2 * pad, h - 2 * pad, ((pad, pad), (pad, pad), (0, 0))

        def sheet(ref):
            a = scaled(np.asarray(glb.image(ref[0])), tuple(int(q) for q in v['base']))
            (l, t), (r, b) = v['window']
            return scaled(looked_up(a, ref[3], l, r, t, b), (iw, ih))
        a = sheet(v['color']) if v['color'] else np.full((ih, iw, 4), 255, np.uint8)
        color[y0:y0 + h, x0:x0 + w] = np.pad(adjusted(a[..., :3], v, tint), edge, 'edge')
        filled.append(color[y0:y0 + h, x0:x0 + w].reshape(-1, 3).mean(0))
        if v['clear']:
            alpha[y0:y0 + h, x0:x0 + w] = np.pad(a[..., 3], edge[:2], 'edge')
        if v['normal']:
            n = sheet(v['normal'])[..., :3].astype(np.float32) / 127.5 - 1
            n[..., :2] *= v['bump']
            n[..., 2] = np.maximum(n[..., 2], 0.05)      # (never pointing into the surface)
            n /= np.linalg.norm(n, axis=2, keepdims=True)
            n = np.round(n * 127.5 + 127.5).astype(np.uint8)
            normal[y0:y0 + h, x0:x0 + w] = np.pad(np.asarray(game_normal(n)), edge, 'edge')
        for x, faces in places:
            uv = (x['corners'][faces] * v['base'] - v['window'][0]) * (iw, ih) / v['size'] if v['window'] else \
                np.full((len(faces), 3, 2), 8.0)
            x['corners'][faces] = (np.clip(uv, 0, (iw, ih)) + (x0 + pad, y0 + pad)) / (W, H)
        text = f'"{glb.name(v["color"][0])}"' if v['color'] else 'a plain colour'
        print(f'  {v["name"] or "no material"}: {text}' + (f' and "{glb.name(v["normal"][0])}"' if v['normal'] else ', no normal map')
              + f', {iw}x{ih} pixels' + (f' of {v["size"][0]}x{v["size"][1]}' if (iw, ih) != v['size'] else ''))
    taken = np.zeros((H, W), bool)
    for (x0, y0), (w, h) in zip(spot, final):
        taken[y0:y0 + h, x0:x0 + w] = True
    color[~taken] = np.mean(filled, 0).round()
    return {'color': Image.fromarray(color), 'normal': Image.fromarray(normal), 'alpha': Image.fromarray(alpha)}


def glb_textures(game, by_pak, glb, given):
    """Finds the images in a .glb that are not the game's own. Objects that need a new sheet get their UVs changed in place.
    Returns {(pak name, mesh number): {slot: Picture}} and [(Picture, texture name, key)]."""
    from PIL import Image
    groups, painted, jobs, used = {}, {}, {}, set()
    for stem, objs in by_pak.items():
        if not objs:
            continue
        pak = game.pak(f'actor50/{stem}-tstrm.pak')
        materials, resident = read_materials(pak), {t.key: t for t in pak.textures()}
        for m in read_submeshes(pak):
            if m.index not in objs:
                continue
            mat = materials.get(m.material, {'textures': [], 'params': {}, 'options': set()})
            slots, tint = game_look(mat)
            if not slots['color']:
                continue
            member = {'stem': stem, 'm': m, 'obj': objs[m.index], 'mat': mat, 'slots': slots, 'tint': tint, 'resident': resident}
            groups.setdefault(slots['color'][1], []).append(member)

    def reference(member, what, size):
        """The game's texture as export-mesh writes it."""
        found = member['slots'][what]
        t = found and member['resident'].get(found[1])
        if not t or t.faces != 1 or t.fmt not in FORMATS:
            return None
        im = largest_mip(game.full_size(t)[0], max(size)).convert('RGB')
        return im if im.size == size else im.resize(size)

    def same(member, look, what):
        """Whether a material of the .glb still shows the game's own texture."""
        if look[what] is None:
            return look['name'] == member['m'].short
        im = glb.image(look[what][0])
        old = reference(member, what, im.size)
        if old is None:
            return False
        new = np.asarray(im.convert('RGB')).astype(np.int16)
        old = np.asarray(old).astype(np.int16)
        if what == 'normal':
            old = np.concatenate([old[..., :1], 255 - old[..., 1:2], old[..., 2:]], 2)
        d = np.abs(new - old).max(2)
        return bool((d > 12).mean() < 0.0002)

    def adjusted(rgb, look, tint):
        """Colours as they must be stored, so that they look right after the game's material has tinted them."""
        k = [min(4.0, f / max(t, .05)) for f, t in zip(look['factor'], tint)]
        if max(abs(x - 1) for x in k) < .02:
            return rgb
        table = np.arange(256) / 255.0
        return np.stack([(np.clip(table ** 2.2 * k[c], 0, 1) ** (1 / 2.2) * 255).round().astype(np.uint8)[rgb[..., c]]
                         for c in range(3)], -1)

    for color_key, members in groups.items():
        name = texture_name(color_key)
        looks = {}                                       # number in the .glb -> look, of all members
        for x in members:
            x['faces'] = x['obj']['face_look']
            x['looks'] = [int(i) for i in np.unique(x['faces'])]
            for i in x['looks']:
                looks[i] = glb.looks[i] if i >= 0 else {'name': '', 'color': None, 'normal': None, 'factor': (.5, .5, .5), 'clear': False, 'bump': 1}
        fitted = [v for v in looks.values() if v['name'].startswith('new_character') and not v['color']]
        if name in given or fitted:                      # (the images come as files)
            continue
        own = {(id(x), i): (same(x, looks[i], 'color'), same(x, looks[i], 'normal') if x['slots']['normal'] else True)
               for x in members for i in x['looks']}
        if all(a and b for a, b in own.values()) and all(len(x['looks']) == 1 for x in members):
            continue
        used |= {looks[i]['name'] for i in looks}
        for v in looks.values():
            if not v['color']:
                print(f'  ! The material "{v["name"]}" has no image in the .glb, only a colour. If it should have one: in Blender '
                      'connect an Image Texture straight to "Base Color" of its Principled BSDF, and export again.')
        full = {}
        for what in ('color', 'alpha', 'normal'):
            found = next((x['slots'][what] for x in members if x['slots'][what]), None)
            t = found and next((x['resident'].get(found[1]) for x in members if x['resident'].get(found[1])), None)
            if t:
                full[what] = game.full_size(t)[0]
        W, H = full['color'].width, full['color'].height
        k = max(1, 2048 // max(W, H))
        W, H = W * k, H * k
        # One image for everything, laid out as the game's: the picture itself is the new texture
        first = looks[next(iter(looks))]
        plain = len(looks) == 1 and first['color'] is not None
        for x in members:
            number, scale = uv_mapping(x['mat'], 'COLOR_1_COLOR_MAP', 9)
            x['number'], x['scale'] = number, scale
        cells = {}                                       # what is shown -> [look, tint, [(member, faces)]]
        for x in members:
            for i in x['looks']:
                v = looks[i]
                key = (v['color'], v['normal'], v['factor'], v['clear'], tuple(round(t, 2) for t in x['tint']))
                cells.setdefault(key, [dict(v), x['tint'], []])[2].append((x, np.nonzero(x['faces'] == i)[0]))
        cells = list(cells.values())
        plain = plain and len(cells) == 1
        area = {}
        for c, (v, tint, places) in enumerate(cells):
            for x, faces in places:
                p = x['obj']['POSITION'][x['obj']['tris'][faces]].astype(np.float64)
                area[c] = area.get(c, 0) + float(np.linalg.norm(np.cross(p[:, 1] - p[:, 0], p[:, 2] - p[:, 0]), axis=1).sum())
                ref = v['color'] or v['normal']
                uv = x['obj'].get(f'TEXCOORD_{ref[1] if ref else 0}', x['obj'].get('TEXCOORD_0'))
                if uv is None:
                    uv = np.zeros((len(x['obj']['POSITION']), 2))
                uv = transformed(np.nan_to_num(uv.astype(np.float64)), ref[2] if ref else ((0, 0), 0, (1, 1)))
                x.setdefault('corners', np.zeros((len(x['obj']['tris']), 3, 2)))[faces] = uv[x['obj']['tris'][faces]]
        sheets = {}
        if plain:
            v, tint, _ = cells[0]
            im = glb.image(v['color'][0])
            a = np.asarray(im)
            sheets['color'] = Image.fromarray(adjusted(a[..., :3], v, tint))
            if 'alpha' in full and v['clear']:
                sheets['alpha'] = Image.fromarray(a[..., 3])
            if 'normal' in full:
                sheets['normal'] = game_normal(np.asarray(glb.image(v['normal'][0]))[..., :3]) if v['normal'] else \
                    Image.new('RGB', (64, 64), (128, 128, 255))
            print(f'  {name}: "{glb.name(v["color"][0])}" from the .glb')
        else:
            sheets = joined_sheet(glb, cells, area, W, H, k, 'alpha' in full, adjusted)
            for v, _, _ in cells:
                if v['clear'] and 'alpha' not in full and v['size']:
                    print(f'  ! "{v["name"]}" is see-through in Blender, but {members[0]["stem"]}.{members[0]["m"].short} is solid in the '
                          'game: hair or lashes there get visible edges. For soft edges join that part into a game object that is '
                          'see-through, like the hair or the eyelashes, instead.')
        new_layout = not plain or any(v['name'] != x['m'].short for x in members for v in (looks[i] for i in x['looks']))
        if new_layout and members[0]['slots']['normal'] and not any(v['normal'] for v in looks.values()):
            print('  ! None of your materials has a normal map in the .glb. If they should have: in Blender connect the image to a Normal '
                  'Map node (image on "Non-Color"), and that to "Normal" of the Principled BSDF.')
        if new_layout:
            sheets['shine'] = Image.new('RGB', (64, 64), (SHINE_GREY,) * 3)
        for what, im in sheets.items():
            for x in members:
                found = x['slots'][what]
                if not found or found[1] in jobs and what != 'color':
                    continue
                slot, key = found
                if what == 'normal' and plain and all(b for _, b in own.values()):
                    continue
                t = x['resident'].get(key)
                if what != 'color' and not may_write(game, key, x['stem']):
                    if what == 'normal':
                        print(f'  ! {texture_name(key)} is used by many others, so your normal map cannot go there and the old one stays: '
                              'the light on the model will look wrong. Join it into another object of the game instead.')
                    continue
                if what != 'color' and strangers(game, key, x['stem']):
                    print(f'  {texture_name(key)} is also on {", ".join(strangers(game, key, x["stem"])[:4])}: they get the new one too')
                if not t or game.full_size(t)[0].fmt not in ENCODERS or t.faces != 1:
                    print(f'  ! {texture_name(key)} has a format that cannot be written, it stays as it is')
                    continue
                picture_ = jobs.setdefault(key, (Picture(im, f'{texture_name(key)} (from the .glb)'), texture_name(key), key))[0]
                if new_layout:                           # (a drawing on the game's own texture stays with this outfit)
                    painted.setdefault((x['stem'], x['m'].index), {})[slot] = picture_
        others = strangers(game, color_key, members[0]['stem'])
        if others:
            print(f'  ! {name} is also on {", ".join(others[:4])}{" and more" if len(others) > 4 else ""}: they get the new image too')
        for x in members:                                # new UVs, where the layout is not the file's
            v = looks[x['looks'][0]]
            count = 1 + max((int(k[9:]) for k in x['obj'] if k.startswith('TEXCOORD_')), default=0)
            at = (min(x['number'], count - 1), tuple(x['scale']))
            if plain and (v['color'][1], v['color'][2]) in ((at[0], ((0, 0), 0, at[1])), (at[0], ((0, 0), 0, (1, 1)))) and \
                    x['number'] < count and tuple(x['scale']) == v['color'][2][2]:
                continue
            respread(x['obj'], x['corners'], x.get('gone'))
            uvs = [s for s in UV_SEMANTICS if s in x['m'].streams]
            if uvs:
                sem = uvs[min(x['number'], len(uvs) - 1)]
                x['obj']['sheet'] = {sem: (x['obj'].pop('new_uv') / np.array(x['scale'])).astype('<f4')}
                number, scale = uv_mapping(x['mat'], 'NORMAL_1_NORMAL_MAP', len(uvs))
                x['obj']['sheet'].setdefault(uvs[number], (x['obj']['sheet'][sem] * np.array(x['scale']) / np.array(scale)).astype('<f4'))
    return painted, list(jobs.values())


def game_normal(rgb):
    """Blender's green points up, the game's down."""
    from PIL import Image
    return Image.fromarray(np.stack([rgb[..., 0], 255 - rgb[..., 1], rgb[..., 2]], -1).astype(np.uint8))


def respread(obj, corners, gone):
    """Gives every corner of every triangle its own new UV; vertices are doubled where faces disagree."""
    tris = obj['tris']
    if gone is not None and gone.any() and not gone.all():
        tris, corners = tris[~gone], corners[~gone]
        print(f'    {int(gone.sum())} invisible triangles left out')
    uv = corners.reshape(-1, 2)
    d1, d2 = corners[:, 1] - corners[:, 0], corners[:, 2] - corners[:, 0]
    side = np.repeat(d1[:, 0] * d2[:, 1] < d1[:, 1] * d2[:, 0], 3)       # (mirrored parts need their own normal map direction)
    rows = np.concatenate([tris.reshape(-1, 1), np.round(uv * 65536).astype(np.int64), side[:, None]], 1)
    _, first, back = np.unique(rows, axis=0, return_index=True, return_inverse=True)
    vertex = tris.reshape(-1)[first]
    count = len(obj['POSITION'])
    for k in [k for k, v in obj.items() if k[:1].isupper() or k.startswith('_')]:
        if len(obj[k]) == count:
            obj[k] = obj[k][vertex]
    obj['tris'], obj['new_uv'] = back.reshape(-1, 3), uv[first]


# ---- models back into the game -------------------------------------------------------------------------------------------
# An edited .glb is compared with the game's meshes. A mesh whose vertices only moved keeps its arrays. A new or changed one
# is written into the room that the arrays of replaced and removed meshes leave in the pak, so the pak keeps its size: only
# pointers, counts and the arrays themselves change.

GLTF_TYPES = {5120: 'i1', 5121: 'u1', 5122: '<i2', 5123: '<u2', 5125: '<u4', 5126: '<f4'}
GLTF_COUNTS = {'SCALAR': 1, 'VEC2': 2, 'VEC3': 3, 'VEC4': 4, 'MAT4': 16}
MOVED = 5e-5                                             # metres; Blender's round trip alone stays under 2e-5


class NoRoom(Exception):
    pass


EXPORT = ('Export again: File > Export > glTF 2.0, Format "glTF Binary (.glb)", and under Data > Mesh tick UVs, Normals and '
          'Attributes; Data > Skinning on; Data > Material: Materials "Export", Images "Automatic".')


def read_glb(path):
    """({object name: arrays}, name of the armature, GlbMaterials)"""
    with open(path, 'rb') as f:
        data = f.read()
    if data[:4] != b'glTF':
        raise Stop(f'{os.path.basename(path)} is not a .glb file.', EXPORT, 'Choose the new .glb.')
    n = u32(data, 12)
    doc, blob = json.loads(data[20:20 + n]), data[28 + n:]

    def array(i):
        a = doc['accessors'][i]
        v = doc['bufferViews'][a['bufferView']]
        kind, count = np.dtype(GLTF_TYPES[a['componentType']]), GLTF_COUNTS[a['type']]
        start = v.get('byteOffset', 0) + a.get('byteOffset', 0)
        stride = v.get('byteStride') or kind.itemsize * count
        return np.ndarray((a['count'], count), kind, blob, start, (stride, kind.itemsize)).copy()
    out, rig, turned = {}, '', []
    above = {k: i for i, n in enumerate(doc.get('nodes', [])) for k in n.get('children', [])}
    parents = {n.get('name', ''): doc['nodes'][above[i]].get('name', '') for i, n in enumerate(doc.get('nodes', [])) if i in above}
    for node in doc.get('nodes', []):
        if 'mesh' not in node:
            continue
        prims, tris, first, shown = [], [], 0, []
        for p in doc['meshes'][node['mesh']]['primitives']:
            if p.get('mode', 4) != 4:
                continue
            prims.append({k: array(i) for k, i in p['attributes'].items()})
            count = len(prims[-1]['POSITION'])
            tris.append((array(p['indices'])[:, 0] if 'indices' in p else np.arange(count)).astype(np.int64) + first)
            shown.append(np.full(len(tris[-1]) // 3, p.get('material', -1)))
            first += count
        if not prims:
            continue
        obj = {k: np.concatenate([p[k] for p in prims]) for k in prims[0] if all(k in p for p in prims)}
        obj['tris'], obj['face_look'], obj['parents'] = np.concatenate(tris).reshape(-1, 3), np.concatenate(shown), parents
        if any(node.get(k, d) != d for k, d in (('translation', [0, 0, 0]), ('rotation', [0, 0, 0, 1]), ('scale', [1, 1, 1]))) \
                or 'matrix' in node:
            turned.append(node.get('name', ''))
        if 'skin' in node:
            skin = doc['skins'][node['skin']]
            obj['bones'] = [doc['nodes'][j].get('name', '') for j in skin['joints']]
            rig = rig or skin.get('name', '')
        out[re.sub(r'\.\d{3}$', '', node['name']) if re.search(r'\.\d+\.\d{3}$', node['name']) else node['name']] = obj
    if turned:
        raise Stop(f'{"These objects were" if len(turned) > 1 else "This object was"} moved, turned or scaled as a whole: '
                   f'{", ".join(turned)}. The game only knows the vertices, so the place would be wrong.',
                   'In Blender, in Object Mode, click the object (Shift+click for several).',
                   'Press Ctrl+A and choose "All Transforms". It must not jump away from the character; if it does, undo, and '
                   'move it to the right place first.', EXPORT)
    return out, rig, GlbMaterials(doc, blob)


def flat_skin(obj, skeleton, label):
    """(influences per vertex, joints, weights) for the game's skeleton."""
    sets = sorted(k for k in obj if k.startswith('JOINTS_'))
    if not sets or 'bones' not in obj:
        raise Stop(f'{label} has no bone weights in the .glb, so the game could not move it.',
                   'In Blender click the object. Under Modifiers it needs an Armature modifier whose Object is the game\'s armature '
                   '(ellie_rig or the like).',
                   'Under Object Data > Vertex Groups there must be groups with the names of the bones. If there are none: Scripting '
                   'tab > Open > blender/copy_weights.py (in the tool\'s folder) > Run. It takes them from the game character.', EXPORT)
    J = np.concatenate([obj[k] for k in sets], 1).astype(np.int64)
    W = np.concatenate([obj['WEIGHTS_' + k[7:]].astype(np.float64) / (1 if obj['WEIGHTS_' + k[7:]].dtype.kind == 'f' else
                        np.iinfo(obj['WEIGHTS_' + k[7:]].dtype).max) for k in sets], 1)
    index = {n: i for i, n in reversed(list(enumerate(skeleton.names)))}
    strange = {}

    def bone(name):
        """The bone of this part for a bone of the .glb. Those of hair and clothes that another part has: the one they hang on."""
        at = name
        for _ in range(100):
            i = index.get(at, index.get(re.sub(r'\.\d+$', '', at), -1))
            if i >= 0 or at not in obj.get('parents', {}):
                break
            at = obj['parents'][at]
        if at != name and i >= 0 and name not in index and re.sub(r'\.\d+$', '', name) not in index:
            strange[name] = skeleton.names[i]
        return i
    table = np.array([bone(n) for n in obj['bones']])
    moved = np.array([n in strange for n in obj['bones']])[J] & (W > 1e-3)
    if moved.any():
        to = sorted({strange[n] for n in np.array(obj['bones'])[np.unique(J[moved])]})
        print(f'    {int(moved.any(1).sum())} vertices were on bones that only hair or cloth has; they move with {", ".join(to[:5])} now')
    J = table[J]
    W = np.where(J < 0, 0, W)
    W[W < 1e-3] = 0
    bare = W.sum(1) <= 0
    if bare.mean() > 0.2:
        names = [n for n, i in zip(obj['bones'], table) if i < 0]
        raise Stop(f'{label}: {int(bare.sum())} of its {len(bare)} vertices are on no bone of the game'
                   + (f' (they use {", ".join(names[:6])}{" ..." if len(names) > 6 else ""}).' if names else ', they have no weights at all.'),
                   'If this is a new character: put it on the game\'s bones with blender/fit_character.py (Scripting tab > Open > Run; '
                   'select the new character first).',
                   'If it already stands exactly on the game character: blender/copy_weights.py gives it the weights of the game '
                   'character.',
                   'To see the vertices: Edit Mode > Select > Select All by Trait > Ungrouped Vertices.', EXPORT)
    if bare.any():                                       # (a few that were missed: like the nearest one that has weights)
        have, pos = np.nonzero(~bare)[0], obj['POSITION'].astype(np.float32)
        for i in range(0, int(bare.sum()), 256):
            these = np.nonzero(bare)[0][i:i + 256]
            near = have[((pos[these, None] - pos[have][None]) ** 2).sum(2).argmin(1)]
            J[these], W[these] = J[near], W[near]
        print(f'    {int(bare.sum())} vertices had no weights; they move with the nearest ones that have some')
    W /= W.sum(1, keepdims=True)
    order = np.argsort(-W, axis=1, kind='stable')
    J, W = np.take_along_axis(J, order, 1), np.take_along_axis(W, order, 1)
    if (W > 0).sum() > 65535 and len(W) <= 65535:        # (more the format does not hold: the smallest ones go)
        extra = np.sort(np.where(W[:, 1:] > 0, W[:, 1:], np.inf), axis=None)
        limit = extra[int((W > 0).sum()) - 65535 - 1]
        W[:, 1:][W[:, 1:] <= limit] = 0
        W /= W.sum(1, keepdims=True)
        print(f'    too many bone weights for the game: those under {limit:.0%} are left out')
    keep = W > 0
    return keep.sum(1).astype('<u2'), J[keep].astype('<u2'), W[keep].astype('<f4')


def tangents(pos, nrm, uv, tris):
    """As the game stores them: along +U, and w so that cross(N, T) * w points to -V."""
    a, b, c = (pos[tris[:, k]].astype(np.float64) for k in range(3))
    ua, ub, uc = (uv[tris[:, k]].astype(np.float64) for k in range(3))
    d1, d2 = ub - ua, uc - ua
    det = d1[:, 0] * d2[:, 1] - d2[:, 0] * d1[:, 1]
    s = np.where(np.abs(det) > 1e-12, np.sign(det), 0)[:, None]
    tu, tv = ((b - a) * d2[:, 1:] - (c - a) * d1[:, 1:]) * s, ((c - a) * d1[:, :1] - (b - a) * d2[:, :1]) * s
    T, B = np.zeros((len(pos), 3)), np.zeros((len(pos), 3))
    for k in range(3):
        np.add.at(T, tris[:, k], tu / np.maximum(np.linalg.norm(tu, axis=1, keepdims=True), 1e-12))
        np.add.at(B, tris[:, k], tv / np.maximum(np.linalg.norm(tv, axis=1, keepdims=True), 1e-12))
    T -= nrm * (T * nrm).sum(1, keepdims=True)
    length = np.linalg.norm(T, axis=1, keepdims=True)
    side = np.cross(nrm, np.where(np.abs(nrm[:, :1]) < 0.9, [[1.0, 0, 0]], [[0, 1.0, 0]]))
    side /= np.maximum(np.linalg.norm(side, axis=1, keepdims=True), 1e-12)
    T = np.where(length > 1e-6, T / np.maximum(length, 1e-12), side)
    w = np.where((np.cross(nrm, T) * B).sum(1) < 0, 1.0, -1.0)
    return np.concatenate([T, w[:, None]], 1).astype('<f4')


def same_faces(a, b):
    """Whether two triangle lists hold the same faces (in any order, each starting at any corner)."""
    def tidy(t):
        t = t[(t[:, 0] != t[:, 1]) & (t[:, 1] != t[:, 2]) & (t[:, 0] != t[:, 2])].astype(np.int64)
        k = t.argmin(1)
        t = np.stack([t[np.arange(len(t)), (k + i) % 3] for i in range(3)], 1)
        return np.unique(t, axis=0)
    a, b = tidy(a), tidy(b)
    if a.shape == b.shape and (a == b).all():
        return True
    # (Blender drops the back of a face that is there twice, once for each side)
    a, b = np.unique(np.sort(a, axis=1), axis=0), np.unique(np.sort(b, axis=1), axis=0)
    return a.shape == b.shape and bool((a == b).all())


def compare(m, obj, skeleton, label):
    """What changed in a mesh: None, or {'pos', 'nrm', 'uv'} of its old vertices, or all arrays of a new one."""
    P, tris = obj['POSITION'].astype('<f4'), obj['tris']
    if 'NORMAL' not in obj or 'TEXCOORD_0' not in obj:
        lost = 'normals' if 'NORMAL' not in obj else 'UV map'
        raise Stop(f'{label} has no {lost} in the .glb.' + (' Without one the game does not know where the image goes.' if lost != 'normals' else ''),
                   *(['In Blender click the object, and look under Object Data > UV Maps. If the list is empty: Edit Mode, press A, '
                      'then U > Smart UV Project.'] if lost != 'normals' else []), EXPORT)
    N = obj['NORMAL'].astype(np.float64)
    N /= np.maximum(np.linalg.norm(N, axis=1, keepdims=True), 1e-9)
    uvs = [x for x in UV_SEMANTICS if x in m.streams]
    U = {sem: obj[f'TEXCOORD_{k}'].astype('<f4') for k, sem in enumerate(uvs) if f'TEXCOORD_{k}' in obj}
    sheet = obj.get('sheet')                             # (its images were put together anew: glb_textures)
    if sheet:
        U = sheet
    ids = obj.get('_TLMT_VID')
    if ids is not None and not sheet:
        ids = ids[:, 0]
        whole = np.abs(ids - np.round(ids)).max(initial=0) < 1e-3 and ids.min(initial=0) > -0.5 and ids.max(initial=0) < m.vertices
        ids = np.round(ids).astype(np.int64)
        if whole and same_faces(ids[tris], m.tris.reshape(-1, 3)):
            new = {'pos': m.streams[SEM_POS].copy(), 'nrm': m.streams[SEM_NORMAL].copy() if SEM_NORMAL in m.streams else None}
            new['pos'][ids] = P
            if new['nrm'] is not None:
                new['nrm'][ids] = N
            moved = np.abs(new['pos'] - m.streams[SEM_POS]).max(1) > MOVED
            spread = np.abs(new['pos'][ids] - P).max() < MOVED         # (a vertex torn apart is not the same one)
            uv_same = all(np.abs(U[s] - m.streams[s][ids]).max() < 2e-4 for s in U)
            counts, joints, weights = flat_skin(obj, skeleton, label) if skeleton else (None,) * 3
            if skeleton and m.skin:
                def dense(c, j, w, count):
                    d = np.zeros((count, len(skeleton.names)), 'f')
                    np.add.at(d, (np.repeat(np.arange(count), c), j), w)
                    return d
                old = dense(*m.skin, m.vertices)
                most = max(int(counts.max()), 1)         # (Blender keeps 4 bones per vertex, the game has up to 8)
                if most < old.shape[1]:
                    old = np.where(old >= np.sort(old, axis=1)[:, -most][:, None], old, 0)
                    old /= np.maximum(old.sum(1, keepdims=True), 1e-9)
                skin_same = np.abs(dense(counts, joints, weights, len(ids)) - old[ids]).max() < 0.02
            else:
                skin_same = True
            if spread and uv_same and skin_same:
                return {'pos': new['pos'], 'nrm': new['nrm']} if moved.any() else None
    if len(P) > 65535:
        raise Stop(f'{label} has {len(P)} vertices, the game allows 65535 per object. (Blender shows fewer: along UV seams and sharp '
                   'edges a vertex counts double.)', f'In Blender give it a Decimate modifier with a Ratio of {60000 / len(P):.2f}.', EXPORT)
    counts, joints, weights = flat_skin(obj, skeleton, label)
    out = {'pos': P, 'nrm': N.astype('<f4'), 'tan': tangents(P, N, list(sheet.values())[-1] if sheet else obj['TEXCOORD_0'], tris), 'tris': tris.reshape(-1).astype('<u2'),
           'counts': counts, 'joints': joints, 'weights': weights}
    for sem in uvs:
        out[f'uv{sem}'] = U[sem] if sem in U else np.repeat(np.median(m.streams[sem], 0, keepdims=True), len(P), 0).astype('<f4')
    return out


def fit_shadow(pak, changes, number, sources):
    """Puts a shadow for the new meshes into `changes`, as fine as there is room for. Returns whether one fits."""
    for grid in (1e-5, 0.006, 0.01, 0.015, 0.022, 0.03, 0.04):
        try:
            changes[number] = shadow_of(sources, grid)
            write_meshes(pak, changes)
            return True
        except NoRoom:
            pass
    changes[number] = {'removed': np.ones(1, 'u1')}
    return False


def shadow_of(sources, grid=1e-5):
    """One shadow mesh out of several meshes ({'pos', 'tris', 'counts', 'joints', 'weights'}); vertices in the same cell of
    the grid (metres) become one."""
    pos, tris, counts, joints, weights, first = [], [], [], [], [], 0
    for s in sources:
        _, keep, back = np.unique(np.round(s['pos'] / grid).astype(np.int64), axis=0, return_index=True, return_inverse=True)
        starts = np.cumsum(s['counts'].astype(np.int64)) - s['counts']
        pos.append(s['pos'][keep])
        faces = back.reshape(-1)[s['tris'].astype(np.int64)].reshape(-1, 3)
        faces = faces[(faces[:, 0] != faces[:, 1]) & (faces[:, 1] != faces[:, 2]) & (faces[:, 0] != faces[:, 2])]
        tris.append(faces.reshape(-1) + first)
        counts.append(s['counts'][keep])
        at = np.concatenate([np.arange(starts[i], starts[i] + s['counts'][i]) for i in keep]).astype(np.int64)
        joints.append(s['joints'][at])
        weights.append(s['weights'][at])
        first += len(keep)
    if first > 65535:
        raise NoRoom
    return {'pos': np.concatenate(pos), 'tris': np.concatenate(tris).astype('<u2'), 'counts': np.concatenate(counts),
            'joints': np.concatenate(joints), 'weights': np.concatenate(weights)}


def free_room(pak, meshes, changes):
    """[[page, start, end]]: the arrays of replaced and removed meshes; only up to the next place that any other pointer of
    the pak leads to."""
    slots, ranges = set(), []

    def add(slot, size):
        slots.add(slot)
        page, at = pak.ptr(*slot)
        ranges.append((page, at, at + size))
    for m in meshes:
        change = changes.get(m.index)
        if change is None or 'tris' not in change and 'removed' not in change:
            continue
        page, off = m.record
        table = pak.ptr(page, off + 0x30)
        for s in range(len(m.streams)):
            e = table[1] + s * 0x18
            stride = u16(pak.page_data[table[0]], e + 2)
            add((table[0], e + 16), m.vertices * stride)
        add((page, off + 0x40), m.indices * 2)
        if m.skin:
            sp, so = pak.ptr(page, off + 0x60)
            total = len(m.skin[1])
            for k, size in enumerate((m.vertices * 2, m.vertices * 2, total * 2, total * 4)):
                add((sp, so + 8 + k * 8), size)
    others = {}
    for slot in pak.fixups:
        if slot not in slots:
            page, at = pak.ptr(*slot)
            others.setdefault(page, []).append(at)
    for page, at, _, _ in pak.items:
        others.setdefault(page, []).append(at)
    joined = []
    for page, a, b in sorted(ranges):
        b = min([b] + [t for t in others.get(page, []) if a <= t < b])
        if b <= a:
            continue
        if joined and joined[-1][0] == page and a <= (joined[-1][2] + 15) & ~15:
            joined[-1][2] = max(joined[-1][2], b)
        else:
            joined.append([page, a, b])
    return [[p, (a + 15) & ~15, b] for p, a, b in joined if b - ((a + 15) & ~15) >= 16]


def write_meshes(pak, changes):
    """[(offset in the pak, new bytes)] for {submesh number: change}."""
    meshes = read_submeshes(pak)
    out, orders = [], []                                 # orders: (bytes, page and offset of the pointer to them)
    crowded = any('tris' in c for c in changes.values())

    def put(page, off, data):
        out.append((pak.pages[page][0] + off, data))
    for m in meshes:
        change = changes.get(m.index)
        if change is None:
            continue
        page, off = m.record
        table, skin = pak.ptr(page, off + 0x30), pak.ptr(page, off + 0x60)
        streams = []                                     # (semantic, offset of the entry in its page)
        for s in range(len(m.streams)):
            fp, fo = pak.ptr(table[0], table[1] + s * 0x18 + 8)
            streams.append((pak.page_data[fp][fo], table[1] + s * 0x18))
        if 'removed' in change:                          # 3 vertices and one empty triangle stay
            n = min(3, m.vertices)
            if crowded:                                  # (they move, or they would cut the room into small pieces)
                orders.append((bytes(6), page, off + 0x40))
                for sem, e in streams:
                    orders.append((m.streams[sem][:n].tobytes(), table[0], e + 16))
                if skin:
                    some = int(m.skin[0][:n].sum())
                    starts = np.cumsum(m.skin[0][:n].astype(np.int64)) - m.skin[0][:n]
                    for k, a in enumerate((m.skin[0][:n], starts.astype('<u2'), m.skin[1][:some], m.skin[2][:some])):
                        orders.append((a.tobytes(), skin[0], skin[1] + 8 + k * 8))
            else:
                put(*pak.ptr(page, off + 0x40), bytes(6))
            put(page, off + 0x1C, struct.pack('<2I', n, 3))
            for _, e in streams:
                put(table[0], e + 4, struct.pack('<I', n * u16(pak.page_data[table[0]], e + 2)))
            if skin:
                put(skin[0], skin[1] + 4, struct.pack('<I', int(m.skin[0][:n].sum())))
        elif 'tris' not in change:                       # moved vertices
            for sem, e in streams:
                values = {SEM_POS: change.get('pos'), SEM_NORMAL: change.get('nrm')}.get(sem)
                if values is not None:
                    put(*pak.ptr(table[0], e + 16), values.astype('<f4').tobytes())
        else:
            n = len(change['pos'])
            values = {SEM_POS: 'pos', SEM_NORMAL: 'nrm', SEM_TANGENT: 'tan', **{u: f'uv{u}' for u in UV_SEMANTICS}}
            for sem, e in streams:
                data = change.get(values.get(sem, ''))
                if data is None:                         # (vertex colours: what most of the old mesh has)
                    data = np.repeat(np.median(m.streams[sem], 0, keepdims=True), n, 0)
                data = data.astype('<f4').tobytes()
                orders.append((data, table[0], e + 16))
                put(table[0], e + 4, struct.pack('<I', len(data)))
            orders.append((change['tris'].astype('<u2').tobytes(), page, off + 0x40))
            put(page, off + 0x1C, struct.pack('<2I', n, len(change['tris'])))
            if skin:
                counts = change['counts']
                starts = np.cumsum(counts.astype(np.int64)) - counts
                if len(change['joints']) > 65535:
                    raise NoRoom
                for k, a in enumerate((counts, starts.astype('<u2'), change['joints'], change['weights'].astype('<f4'))):
                    orders.append((a.tobytes(), skin[0], skin[1] + 8 + k * 8))
                put(skin[0], skin[1] + 4, struct.pack('<I', len(change['joints'])))
    room = free_room(pak, meshes, changes) if orders else []
    entry = {}
    if orders:
        first = u32(pak.header, u32(pak.header, 0x1C) + 4)
        entry = {slot: first + i * 8 for i, slot in enumerate(pak.fixups)}
        if len(entry) != u32(pak.header, u32(pak.header, 0x1C) + 8):
            raise ValueError(f'{short(pak.source.path)}: doubled entries in the pointer table')
    for data, page, off in sorted(orders, key=lambda o: -len(o[0])):
        fit = [r for r in room if r[2] - r[1] >= len(data)]
        if not fit:
            raise NoRoom
        r = min(fit, key=lambda r: r[2] - r[1])
        put(r[0], r[1], data)
        put(page, off, struct.pack('<Q', r[1]))
        out.append((entry[page, off] + 2, bytes([r[0]])))
        r[1] = min((r[1] + len(data) + 15) & ~15, r[2])
    return out


def signature(pak):
    return [(m.vertices, m.indices, zlib.crc32(m.streams[SEM_POS].tobytes())) for m in read_submeshes(pak)]


def model_changes(game, path, args):
    """[{'paks': [pak, the same model in other paks ...], 'meshes': {number: change}}], the paks looked at, [(texture, name of
    the image that goes there)] for other outfits, and [(Picture, texture name, key)] out of the .glb."""
    objects, rig, glb = read_glb(path)
    by_pak, wrong = {}, []
    for name, obj in objects.items():
        found = re.fullmatch(r'([\w-]+)\.(.+)\.(\d+)', name)
        if not found or f'actor50/{found[1]}-tstrm.pak' not in model_index(game)['models']:
            wrong.append(name)
            continue
        by_pak.setdefault(found[1], {})[int(found[3])] = obj
    for name in args.with_pak:                           # (parts that are not in the file at all, and shall go)
        by_pak.setdefault(pak_stem(name), {})
    scope = {}                                           # what the .glb was made of, where that is known
    for text in args.piece:
        base, _, piece = text.partition(':')
        scope.setdefault(base, set()).add(piece)
    if wrong or not by_pak:
        raise Stop(*unknown_objects(wrong, [n for n in objects if n not in wrong]))
    bones = {b for o in objects.values() for b in o.get('bones', [])}
    stem = re.sub(r'(_rig)?(\.\d+)?$', '', rig)
    whole, hidden = character(game, stem) or ([], set())
    # Was the whole character in the file? The bones of its hair and backpack tell.
    skeletons = {n: find_skeleton(game, game.pak(f'actor50/{n}-tstrm.pak')) for n in {*whole, *by_pak}}
    if whole and not scope and all(sum(b in bones for b in sk.names) > 0.9 * len(sk.names) for n, sk in skeletons.items() if n in whole and sk):
        for n in whole:
            by_pak.setdefault(n, {})
    out, looked = [], []
    painted, pictures = glb_textures(game, by_pak, glb, args.given)
    done = {key for _, _, key in pictures}
    for stem_, objs in by_pak.items():
        where = f'actor50/{stem_}-tstrm.pak'
        pak = game.pak(where)
        looked.append(pak)
        meshes, changes, sources = read_submeshes(pak), {}, []
        numbers = {m.index for m in meshes}
        for i in objs:
            if i not in numbers:
                raise Stop(f'{stem_} has no object number {i}: the number at the end of the name was changed.',
                           'Its objects are ' + ', '.join(f'{stem_}.{m.short}.{m.index}' for m in meshes if SHADOW not in m.material)
                           + '. Give the object in Blender one of these names (F2).', EXPORT)
        # Of a kit only some pieces are in a .glb. Those that are not in it at all stay as they are.
        touched = scope.get(stem_) or ({m.piece for m in meshes if m.index in objs} if stem_ not in whole else None)
        for m in meshes:
            label = f'{stem_}.{m.short}.{m.index}'
            if SHADOW in m.material:
                continue
            as_is = m.skin and {'pos': m.streams[SEM_POS], 'tris': m.tris, 'counts': m.skin[0], 'joints': m.skin[1],
                                'weights': m.skin[2]}
            if m.index not in objs:
                if touched and m.piece not in touched:
                    continue
                if not touched and name_hash(m.piece) in hidden or args.keep_missing or \
                        {stem_, f'{stem_}.{m.index}'} & set(args.keep):
                    if as_is and name_hash(m.piece) not in hidden:
                        sources.append(as_is)
                    continue
                changes[m.index] = {'removed': np.ones(1, 'u1')}
                print(f'  {label}: removed')
                continue
            change = compare(m, objs[m.index], skeletons[stem_], label)
            if change is None:
                sources.append(as_is)
                continue
            changes[m.index] = change
            if 'tris' in change:
                print(f'  {label}: new, {len(change["pos"])} vertices, {len(change["tris"]) // 3} triangles')
                sources.append(change)
            else:
                print(f'  {label}: vertices moved')
                sources.append(dict(as_is, pos=change['pos']))
        if not changes:
            continue
        shadows = [m for m in meshes if SHADOW in m.material]
        only_moved = all('tris' not in c and 'removed' not in c for c in changes.values())
        plain = dict(changes)
        if only_moved:                                   # the shadow moves with the nearest visible vertices
            old = np.concatenate([m.streams[SEM_POS] for m in meshes if SHADOW not in m.material])
            new = np.concatenate([changes[m.index]['pos'] if m.index in changes else m.streams[SEM_POS]
                                  for m in meshes if SHADOW not in m.material])
            for m in shadows:
                p = m.streams[SEM_POS]
                near = np.concatenate([((p[i:i + 256, None] - old[None]) ** 2).sum(2).argmin(1) for i in range(0, len(p), 256)])
                changes[m.index] = {'pos': (p + (new - old)[near]).astype('<f4')}
        elif shadows:
            for m in shadows:
                changes[m.index] = {'removed': np.ones(1, 'u1')}
            if sources:
                if not fit_shadow(pak, changes, shadows[0].index, sources):
                    changes = plain
        try:
            write_meshes(pak, changes)
        except NoRoom:
            for m in shadows:                            # (its room, too: a character without a shadow is better than none)
                changes[m.index] = {'removed': np.ones(1, 'u1')}
            try:
                write_meshes(pak, changes)
                if shadows:
                    print(f'  ! {stem_}: it only fits without its shadow, so it casts none. With fewer vertices it would.')
            except NoRoom:
                raise Stop(*too_big(pak, stem_, meshes, changes)) from None
        # The same model in other paks (dirty versions of an outfit): the edit fits them too
        mine, twins = signature(pak), [where]
        for other, ids in model_index(game)['models'].items():
            if other != where and set(ids) & set(model_skeletons(pak)) and signature(game.pak(other)) == mine:
                twins.append(other)
        out.append({'paks': twins, 'meshes': changes})
        for other in twins[1:]:                          # (the same model can have other colours there)
            theirs = read_materials(game.pak(other))
            for m in read_submeshes(game.pak(other)):
                slots = dict(theirs.get(m.material, {'textures': []})['textures'])
                for slot, picture_ in painted.get((stem_, m.index), {}).items():
                    key = slots.get(slot)
                    if key and key not in done and (may_write(game, key, stem_) if slot not in COLOR_SLOTS else
                                                    not strangers(game, key, stem_)):
                        done.add(key)
                        pictures.append((picture_, texture_name(key), key))
        if len(twins) > 1:
            print(f'  also in {", ".join(pak_stem(t) for t in twins[1:])}, which have the same model')
        users = [n for n, (paks, *_) in read_looks(game).items() if stem_ in paks and n != stem]
        if whole and stem_ != stem and users:
            print(f'  {stem_} is shared: this also changes {", ".join(sorted(users)[:12])}' + (' ...' if len(users) > 12 else ''))
    images = []
    if args.also:
        images = other_outfits(game, stem, by_pak, out, args.also)
    return out, looked, images, pictures


def unknown_objects(wrong, right):
    """Message for objects whose names say nothing."""
    example = right[0] if right else 'ellie.shirt-ingame.5'
    if wrong:
        what = f'{"These objects do" if len(wrong) > 1 else "This object does"} not belong to a model of the game: ' \
            f'{", ".join(wrong[:8])}{" ..." if len(wrong) > 8 else ""}. The name of an object says which part of the game it replaces.'
    else:
        what = 'There is no mesh in this .glb.'
    return (what, f'If it is something new (a hat, a whole character): click it, then Shift+click the game object it shall be part of (like '
            f'{example}), and press Ctrl+J. The one clicked last keeps its name.',
            f'If it is a game object that was renamed: press F2 and give it its old name back ({example}).',
            'If you do not need it (a cube, a bone shape): delete it, or tick Include > Limit to > Selected Objects when exporting, with '
            'only the right ones selected.', EXPORT)


def too_big(pak, stem, meshes, changes):
    """Message for meshes that do not fit: how much they must shrink."""
    room = [r[2] - r[1] for r in free_room(pak, meshes, changes)]
    new = [(m, changes[m.index]) for m in meshes if 'tris' in changes.get(m.index, {})]

    def fits(share):
        left = list(room)
        sizes = []
        for m, c in new:
            n, w = int(len(c['pos']) * share), int(len(c['joints']) * share)
            sizes += [n * 4 * s.shape[1] for s in m.streams.values()] + [int(len(c['tris']) * share) * 2, n * 2, n * 2, w * 2, w * 4]
        for size in sorted(sizes, reverse=True):
            fit = [i for i, r in enumerate(left) if r >= size]
            if not fit:
                return False
            i = min(fit, key=lambda i: left[i])
            left[i] -= (size + 15) & ~15
        return True
    share = 0.98 * next((s / 100 for s in range(95, 4, -2) if fits(s / 100)), 0.05)
    count = sum(len(c['pos']) for _, c in new)
    stay = [f'{stem}.{m.short}.{m.index}' for m in meshes if m.index not in changes and SHADOW not in m.material]
    names = ', '.join(f'{stem}.{m.short}.{m.index} ({len(c["pos"])} vertices)' for m, c in new)
    steps = [f'In Blender give {"each of them" if len(new) > 1 else "it"} a Decimate modifier with a Ratio of {share:.2f}. '
             'Its result is what gets exported, if Data > Mesh > Apply Modifiers is ticked.']
    if stay:
        steps.append('Or make room: delete objects of the game character that you do not need. Still there: ' + ', '.join(stay[:8]) + '.')
    return (f'The new model is too big for {stem}. {names}: about {int(count * share)} vertices fit, you have {count}. (Blender shows fewer: '
            'along UV seams and sharp edges a vertex counts double.)', *steps, EXPORT)


def body_mesh(pak, wanted=''):
    """The mesh whose material suits a whole character: solid, with a colour texture, no skin, hair or eyes."""
    materials, best = read_materials(pak), None
    for m in read_submeshes(pak):
        slots = dict(materials.get(m.material, {'textures': []})['textures'])
        if SHADOW in m.material or not any(k in slots for k in COLOR_SLOTS) or any(k in slots for k in ALPHA_SLOTS) or \
                re.search(r'head|face|skin|arms?(?![a-z])|hands?(?![a-z])|eye|hair|teeth|metal|lens', m.short):
            continue
        score = (bool(wanted) and wanted in m.short, m.vertices)
        if best is None or score > best[0]:
            best = (score, m, slots)
    return best and best[1:]


def other_outfits(game, stem, by_pak, out, wanted):
    """A character that replaces a whole game character, put into its other outfits as well. Adds to `out`; returns
    [(texture of the outfit, name of the image that goes there)]."""
    main = next((o for o in out if o['paks'][0] == f'actor50/{stem}-tstrm.pak'), None)
    new = [(i, c) for i, c in main['meshes'].items() if 'tris' in c and 'nrm' in c] if main else []
    if len(new) != 1 or any('tris' not in c and 'removed' not in c for c in main['meshes'].values()):
        raise Stop('The character can only go into the other outfits when it is one single object that replaces the whole body.',
                   f'In Blender join its parts into one object of {stem}: click them all, the game object last, and press Ctrl+J.',
                   f'Delete the other objects of {stem} (head, hands, legs ...). Hair and backpack may stay.', EXPORT,
                   'Or switch "Also in place of the other outfits" off (without the app: leave out --also).')
    source, change = game.pak(main['paks'][0]), new[0][1]
    mesh = read_submeshes(source)[new[0][0]]
    slots = dict(read_materials(source)[mesh.material]['textures'])
    ids = model_skeletons(source)
    done = {p for o in out for p in o['paks']}
    names = [n for n in read_looks(game) if f'actor50/{n}-tstrm.pak' in model_index(game)['models'] and
             set(model_index(game)['models'][f'actor50/{n}-tstrm.pak']) & set(ids)] if 'all' in wanted else wanted
    images = []
    kept = {label_of([p]) for p, objs in by_pak.items() if objs and p != stem} - {''}

    def textures(name, target):
        for slot, key in target.items():
            if slot not in slots or key == slots[slot]:
                continue
            others = strangers(game, key, stem)
            if not others or slot not in COLOR_SLOTS and may_write(game, key, stem):
                images.append((key, texture_name(slots[slot])))
            elif slot in COLOR_SLOTS:
                print(f'  {name}: its colour texture is also used by {", ".join(others[:3])} and stays: wrong colours there')
    for name in sorted(names):
        where = f'actor50/{name}-tstrm.pak'
        whole = character(game, name)
        if not whole or not set(model_index(game)['models'][where]) & set(ids):
            sys.exit(f'--also {name}: not an outfit of the same skeleton (see: tlmt.py looks {stem})')
        paks, hidden = whole
        for part in paks:
            path = f'actor50/{part}-tstrm.pak'
            if part != name and label_of([part]) in kept:            # (the backpack is still on in the .glb: here too)
                continue
            if path in done:
                if part == name and path in main['paks'][1:]:        # (the same model, but in other colours)
                    pak = game.pak(path)
                    same = next(m for m in read_submeshes(pak) if m.index == new[0][0])
                    textures(name, dict(read_materials(pak)[same.material]['textures']))
                    print(f'  {name}: the same model as {stem}')
                continue
            done.add(path)
            pak = game.pak(path)
            meshes = {m.index: {'removed': np.ones(1, 'u1')} for m in read_submeshes(pak) if name_hash(m.piece) not in hidden}
            if part == name:
                target = body_mesh(pak, mesh.short.split('-')[0])
                if not target:
                    print(f'  {name}: left as it is, it has no suitable material')
                    continue
                meshes[target[0].index] = dict(change)
                for sem in UV_SEMANTICS:                 # (outfits differ in the UV sets they have)
                    if sem in target[0].streams and f'uv{sem}' not in change:
                        meshes[target[0].index][f'uv{sem}'] = change['uv1']
                shadow = next((m for m in read_submeshes(pak) if SHADOW in m.material), None)
                try:
                    if shadow:
                        fit_shadow(pak, meshes, shadow.index, [change])
                    write_meshes(pak, meshes)
                except NoRoom:
                    print(f'  {name}: left as it is, the character does not fit there')
                    continue
                textures(name, target[1])
                print(f'  {name}: the same character, in place of {target[0].short}')
            out.append({'paks': [path], 'meshes': meshes})
    return images


# ---- mods ------------------------------------------------------------------------------------------------------------
# A .tlmod file is a zip: mod.json and, per texture, all its mips as plain rows. It names textures by the game's own key
# and says nothing about archives, so mods can be combined. `play` works out which bytes of which archives that changes
# and writes them to one patch file, which loader/tlmods.so shows to the game (see tlmods.c). Archives are never copied.

MOD_FORMAT = 1


def load_textures(game, wanted):
    """key -> the full-size Texture, for keys of the index."""
    index, paks, found = texture_index(game), {}, {}
    for key in wanted:
        if key in index:
            where = index[key][4]
            if where not in paks:
                paks[where] = {t.key: t for t in Pak(game.file(where)).textures()}
            found[key] = paks[where][key]
    return found


def cmd_make_mod(game, args):
    try:
        from PIL import Image
    except ImportError:
        sys.exit('This needs Pillow: pip install pillow')
    args.given = set()                                   # names of the images that come as files
    for given in args.files:
        inside = os.listdir(given) if os.path.isdir(given) else [os.path.basename(given)]
        args.given |= {n[:-4] for n in inside if n.lower().endswith(('.png', '.dds'))}
    jobs = []                                            # (file, name in textures.json, key, must be changed)
    models, looked, also, drawn = [], [], [], []
    for given in [f for f in args.files if f.lower().endswith('.glb')]:
        if not os.path.isfile(given):
            sys.exit(f'{given}: no such file')
        print(f'{os.path.basename(given)}:')
        found, paks, images, pictures = model_changes(game, given, args)
        models, looked, also, drawn = models + found, looked + paks, also + images, drawn + pictures
    for given in [f for f in args.files if not f.lower().endswith('.glb')]:
        folder = given if os.path.isdir(given) else os.path.dirname(os.path.abspath(given))
        try:
            with open(os.path.join(folder, 'textures.json'), encoding='utf-8') as f:
                info = json.load(f)
        except (OSError, ValueError):
            info = {}
            for t in (t for pak in looked for t in pak.textures()):
                info.setdefault(texture_name(t.key), {'key': t.key})
            info = {n: k for n, k in info.items() if os.path.isfile(os.path.join(folder, n + '.png'))}
            if not info:
                sys.exit(f'{folder} has no textures.json. Edited files must be in the folder export-tex made, or be named like '
                         'textures of the model in a .glb given with them.')
        if os.path.isdir(given):
            jobs += [(os.path.join(folder, n + end), n, info[n]['key'], False) for n in sorted(info)
                     for end in ('.png', '.dds') if os.path.isfile(os.path.join(folder, n + end))]
        else:
            name = os.path.splitext(os.path.basename(given))[0]
            if name not in info or not os.path.isfile(given):
                sys.exit(f'{given}: ' + ('no such file' if not os.path.isfile(given) else
                                         'not a name from textures.json; keep the names export-tex gave'))
            jobs.append((given, name, info[name]['key'], True))
    known = {key for _, _, key, _ in jobs}
    jobs += [(picture_, name, key, False) for picture_, name, key in drawn if key not in known]
    known |= {key for _, _, key in drawn}
    jobs += [(path, name, key, True) for key, wanted in dict(also).items() if key not in known
             for path, name in {(p, n) for p, n, _, _ in jobs} if name == wanted]
    for text in args.texture:
        name, _, path = text.partition('=')
        keys = [name] if name in texture_index(game) else [k for k in texture_index(game) if name in (texture_name(k), art_path(k))]
        if not keys or not os.path.isfile(path):
            sys.exit(f'--texture {text}: ' + ('no such file' if keys else 'no such texture'))
        jobs += [(path, texture_name(key), key, True) for key in keys]
    texs = load_textures(game, {key for _, _, key, _ in jobs})
    done = {}
    for path, name, key, named in jobs:
        tex = texs.get(key)
        if tex is None:
            sys.exit(f'{name}: this version of the game does not have that texture.')
        try:
            if isinstance(path, Picture):
                result = encode_image(path.image, tex)
                result = result and ([result[0]], result[1])
            elif path.lower().endswith('.dds'):
                faces = read_dds(path, tex)
                result = None if faces == linear(tex) else (faces, None)
            elif not named and (tex.faces != 1 or tex.fmt not in ENCODERS):
                continue                                 # (only its DDS can be edited)
            else:
                with Image.open(path) as image:
                    result = encode_image(image, tex)
                    result = result and ([result[0]], result[1])
        except (ValueError, OSError) as e:
            if isinstance(path, Picture):
                print(f'  ! {path.label}: {e}')
                continue
            raise Stop(f'{os.path.basename(path)} cannot be put into the texture {name}: {e}',
                       *(['Save the texture as .dds with the tool, edit that file, and save it with the same compression, size and '
                          'mipmaps (GIMP: File > Export As, .dds).'] if path.lower().endswith('.dds') or tex.fmt not in ENCODERS or tex.faces != 1 else
                         ['Open the image in an image editor and save it as a normal PNG (RGB or RGBA, 8 bits).'])) from None
        file = path.label if isinstance(path, Picture) else os.path.basename(path)
        if result is None:
            if named:
                print(f'  {file}: the same as in the game, left out')
            continue
        if key in done:
            if named:
                sys.exit(f'{name}: given twice')
            print(f'  {file}: changed too, but the PNG is used')
            continue
        done[key] = (name, tex, result[0])
        print(f'  {file}  {tex.width}x{tex.height} {tex.fmt_name}'
              + (f', {result[1] * 100:.1f}% of the picture changed' if result[1] is not None else ''))
    if not done and not models:
        raise Stop('Nothing in this file differs from the game, so there is no mod to make.',
                   'Check that you chose the file you exported last (look at its date).',
                   'In Blender: were the changes made on the objects that came from the game, and not on a copy? Shape keys and '
                   'modifiers only count with Data > Mesh > Apply Modifiers ticked.',
                   'For textures: save the edited image under the same name, over the exported one.')
    out = args.mod if args.mod.endswith('.tlmod') else args.mod + '.tlmod'
    if not os.path.dirname(out):
        out = os.path.join(DATA, 'mods', out)
    os.makedirs(os.path.dirname(os.path.abspath(out)), exist_ok=True)
    kept = read_listing(out) if args.add and os.path.isfile(out) else ({'textures': [], 'models': []}, {})
    listing = {'format': MOD_FORMAT, 'game': 'CUSA00552', 'textures': [], 'models': []}
    with zipfile.ZipFile(out + '.tmp', 'w', zipfile.ZIP_DEFLATED) as z:
        for i, (key, (name, tex, faces)) in enumerate(done.items()):
            listing['textures'].append({'key': key, 'name': name, 'format': tex.fmt, 'width': tex.width,
                                        'height': tex.height, 'mips': tex.mips, 'faces': tex.faces, 'file': f'{i}.bin'})
            z.writestr(f'{i}.bin', b''.join(b''.join(f) for f in faces))
        for i, model in enumerate(models):
            listing['models'].append({'paks': model['paks'], 'file': f'model{i}.npz'})
            buf = io.BytesIO()
            np.savez(buf, **{f'{k}_{n}': a for k, c in model['meshes'].items() for n, a in c.items() if a is not None})
            z.writestr(f'model{i}.npz', buf.getvalue())
        new = {p for m in listing['models'] for p in m['paks']}
        for t in kept[0]['textures']:                    # (--add: what the mod had already and is not replaced now)
            if t['key'] not in done:
                name = f'{len(listing["textures"])}.bin'
                z.writestr(name, kept[1][t['file']])
                listing['textures'].append(dict(t, file=name))
        for m in kept[0]['models']:
            if set(m['paks']) - new:
                name = f'model{len(listing["models"])}.npz'
                z.writestr(name, kept[1][m['file']])
                listing['models'].append({'paks': [p for p in m['paks'] if p not in new], 'file': name})
        z.writestr('mod.json', json.dumps(listing, indent=1))
    os.replace(out + '.tmp', out)
    print(f'{len(listing["textures"])} textures, {len(listing["models"])} models, {os.path.getsize(out) / 1e6:.1f} MB: {out}')


def read_listing(path):
    """(mod.json, {file in the mod: bytes})"""
    with zipfile.ZipFile(path) as z:
        listing = json.loads(z.read('mod.json'))
        if listing.get('format') != MOD_FORMAT:
            raise ValueError('made by a newer version of this tool')
        listing.setdefault('models', [])
        return listing, {e['file']: z.read(e['file']) for e in listing['textures'] + listing['models']}


def read_mod(path):
    """([(texture entry of mod.json, [face][mip] -> bytes)], [([paks], {mesh number: change})])"""
    with zipfile.ZipFile(path) as z:
        listing = json.loads(z.read('mod.json'))
        if listing.get('format') != MOD_FORMAT:
            raise ValueError('made by a newer version of this tool')
        out = []
        for t in listing['textures']:
            _, block, bpe = FORMATS[t['format']]
            data, pos, faces = z.read(t['file']), 0, []
            for _ in range(t['faces']):
                faces.append([])
                for i in range(t['mips']):
                    w, h = max(1, t['width'] >> i), max(1, t['height'] >> i)
                    n = ((w + block - 1) // block) * ((h + block - 1) // block) * bpe
                    faces[-1].append(data[pos:pos + n])
                    pos += n
            if pos != len(data):
                raise ValueError(f'damaged data for {t["name"]}')
            out.append((t, faces))
        models = []
        for m in listing.get('models', []):
            meshes = {}
            with np.load(io.BytesIO(z.read(m['file'])), allow_pickle=False) as arrays:
                for name in arrays.files:
                    number, what = name.split('_', 1)
                    meshes.setdefault(int(number), {})[what] = arrays[name]
            models.append((m['paks'], meshes))
        return out, models


def find_mod(text):
    for path in (text, text + '.tlmod', os.path.join(DATA, 'mods', text), os.path.join(DATA, 'mods', text + '.tlmod')):
        if os.path.isfile(path):
            return path
    sys.exit(f'No mod "{text}" (looked here and in {os.path.join(DATA, "mods")}).')


class ModdedArchive:
    """An archive with changed bytes inside its files, as a list of pieces of the original and of new data."""

    def __init__(self, archive):
        self.archive = archive
        self.old_size = os.path.getsize(archive.path)
        archive.file.seek(0)
        head = archive.file.read(16)
        archive.file.seek(0)
        self.toc = bytearray(archive.file.read(struct.unpack('>I', head[12:])[0]))
        self.over = []                                   # (offset in the archive, new bytes)
        self.tail = []                                   # new end: bytes, or (offset, length) in the original
        self.size = self.old_size

    def add(self, piece):
        self.tail.append(piece)
        self.size += len(piece) if isinstance(piece, (bytes, bytearray)) else piece[1]

    def change(self, number, edits):
        """edits: [(offset in file `number`, bytes)], the file's size stays."""
        a = self.archive
        first, size, off = a.entries[number]
        count = (size + a.block - 1) // a.block
        touched = sorted({b for o, d in edits for b in range(o // a.block, (o + len(d) - 1) // a.block + 1)})
        if all(a.sizes[first + b] == 0 and (b + 1) * a.block <= size for b in touched):
            self.over += [(off + o, d) for o, d in edits]     # not compressed: right in place
            return
        # Compressed: the file moves to the end of the archive, with its changed blocks compressed again. All others are
        # only references to the original, so this costs no space.
        if sum(1 for e in a.entries if e[0] == first and e[1]) != 1:
            raise ValueError(f'file {number} of {a.path} shares its data with another file')
        new = {}
        for b in touched:
            start = b * a.block
            data = bytearray(a.read(number, start, a.block))
            for o, d in edits:
                lo, hi = max(o, start), min(o + len(d), start + len(data))
                if lo < hi:
                    data[lo - start:hi - start] = d[lo - o:hi - o]
            packed = zlib.compress(bytes(data), 9)
            new[b] = packed if len(packed) < len(data) else bytes(data)
        begin, at = self.size, off
        for b in range(count):
            stored = a.sizes[first + b] or a.block
            if b in new:
                self.add(new[b])
                struct.pack_into('>H', self.toc, 32 + len(a.entries) * 30 + (first + b) * 2, len(new[b]) & 0xFFFF)
            elif self.tail and isinstance(self.tail[-1], tuple) and sum(self.tail[-1]) == at:
                self.tail[-1] = (self.tail[-1][0], self.tail[-1][1] + stored)
                self.size += stored
            else:
                self.add((at, stored))
            at += stored
        self.toc[32 + number * 30 + 25:32 + number * 30 + 30] = begin.to_bytes(5, 'big')

    def extents(self, data):
        """[(start, length, source offset, 0 original or 1 patch data)]; new bytes are added to `data`."""
        out, at = [], 0

        def put(length, source, new):
            nonlocal at
            if length:
                out.append((at, length, source, new))
                at += length

        def fresh(b):
            start = len(data)
            data.extend(b)
            put(len(b), start, 1)
        last = 0
        for off, b in sorted([(0, bytes(self.toc))] + self.over, key=lambda x: x[0]):
            if off < last:
                raise ValueError('two changes overlap')
            put(off - last, last, 0)
            fresh(b)
            last = off + len(b)
        put(self.old_size - last, last, 0)
        for piece in self.tail:
            if isinstance(piece, tuple):
                put(piece[1], piece[0], 0)
            else:
                fresh(piece)
        return out


def identity(path):
    """The two numbers by which the loader knows a file, whatever path it is opened by."""
    if os.name != 'nt':
        st = os.stat(path)
        return st.st_dev, st.st_ino
    import ctypes
    import msvcrt
    info = (ctypes.c_uint32 * 13)()                        # BY_HANDLE_FILE_INFORMATION
    with open(path, 'rb') as f:
        if not ctypes.windll.kernel32.GetFileInformationByHandle(ctypes.c_void_p(msvcrt.get_osfhandle(f.fileno())), info):
            raise ctypes.WinError()
    return info[7], info[11] << 32 | info[12]              # volume serial number, file index


def make_patch(game, mods, path):
    """Writes the patch file for the loader; returns the archives it changes."""
    index, wanted, models = texture_index(game), {}, {}
    for mod in mods:
        try:
            textures, changed_models = read_mod(mod)
            for entry, faces in textures:
                if entry['key'] in wanted:
                    print(f'  {entry["name"]}: in two mods, the one of {os.path.basename(mod)} is used')
                wanted[entry['key']] = (entry, faces)
            for paks, meshes in changed_models:
                for where in paks:
                    if where in models:
                        print(f'  {pak_stem(where)}: in two mods, the one of {os.path.basename(mod)} is used')
                    if MAIN + where not in game.files and where not in game.files:
                        raise ValueError(f'this version of the game does not have {where}')
                    models[where] = meshes
        except (ValueError, KeyError, zipfile.BadZipFile) as e:
            sys.exit(f'{mod}: {e}')
    by_pak = {}
    for key, (entry, _) in wanted.items():
        if key not in index:
            sys.exit(f'{entry["name"]}: this version of the game does not have that texture.')
        for where in [index[key][4]] + index[key][5]:
            by_pak.setdefault(where, set()).add(key)
    changed = {}                                         # archive path -> ModdedArchive
    places = 0
    for where in sorted({*by_pak, *models}):
        keys = by_pak.get(where, set())
        for f in game.copies[game.file(where).path]:
            edits, pak = [], Pak(f)
            if where in models:
                try:
                    edits += write_meshes(pak, models[where])
                except NoRoom:
                    sys.exit(f'{pak_stem(where)}: the model does not fit in {os.path.basename(f.archive.path)}')
            for t in pak.textures():
                if t.key not in keys:
                    continue
                entry, faces = wanted[t.key]
                first = next((i for i in range(entry['mips']) if (max(1, entry['width'] >> i), max(1, entry['height'] >> i))
                              == (t.width, t.height)), None)
                if first is None or t.fmt != entry['format'] or first + t.mips > entry['mips'] or t.faces != entry['faces']:
                    sys.exit(f'{entry["name"]}: {short(f.path)} has another kind of this texture')
                edits.append((t.pak.data_start + t.data_off, tiled(t, faces, first)))
            if edits:
                a = changed.setdefault(f.archive.path, None) or ModdedArchive(f.archive)
                changed[f.archive.path] = a
                a.change(f.number, edits)
                places += 1
    data, tables = bytearray(), []
    for p, a in changed.items():
        tables.append((p, identity(p), a, a.extents(data)))
    size = 8 + 4 + sum(8 * 4 + 8 + len(os.fsencode(os.path.basename(p))) + 32 * len(x) for p, _, _, x in tables)
    out = bytearray(b'TLPATCH1' + struct.pack('<I', len(tables)))
    for p, (dev, ino), a, extents in tables:
        name = os.fsencode(os.path.basename(p))
        out += struct.pack('<4Q2I', dev, ino, a.old_size, a.size, len(extents), len(name)) + name
        for start, length, source, new in extents:
            out += struct.pack('<3Q2I', start, length, source + (8 + size if new else 0), new, 0)
    assert len(out) == size
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path + '.tmp', 'wb') as f:
        f.write(struct.pack('<Q', size) + out + data)
    os.replace(path + '.tmp', path)
    print(f'{len(wanted)} textures and {len(models)} models: {places} files in {len(changed)} archives changed; {os.path.getsize(path) / 1e6:.1f} MB of '
          'changes, no archive copied')
    return sorted(os.path.basename(p) for p in changed)


PORT = 'TLOU-Remastered-' + ('windows' if os.name == 'nt' else 'linux')
PORT_GAME = 'TLOU Game.exe' if os.name == 'nt' else 'TLOU-Game'           # by these a folder is known as the port's
PORT_LAUNCHER = 'TLOU Launcher.exe' if os.name == 'nt' else 'TLOU-Launcher'


def play_windows(game, args, port):
    """As cmd_play. The port's .exe files only run its Python scripts; here they are run through loader/play_windows.py,
    which puts the loader into the game when they start it."""
    script = os.path.join(port, *(('launcher', 'tlou_launcher.pyw') if args.launcher else ('tools', 'run_game.py')))
    python = os.path.join(port, 'python', 'python.exe')
    if not os.path.isfile(python):
        python = sys.executable                            # (the port from its source: its Python is the installed one)
    if not os.path.isfile(script):
        raise Stop(f'{script} is missing.', 'Download the PC port again and unpack the whole .zip.',
                   'Choose its folder (the one with TLOU Game.exe) with Edit > Folders, or --port.')
    command = [python, script]
    if not args.launcher:                                  # (the launcher may have another copy of the game chosen)
        command += ['--game', game.root]
    env = {k: v for k, v in os.environ.items() if k not in ('TLMT_PATCH', 'TLMT_LOG', 'TLMT_DLL')}
    changed, log = [], cache_file('mods.log')
    if args.mods:
        patch, loader = cache_file('mods.patch'), os.path.join(TOOL, 'loader', 'tlmods.dll')
        try:
            changed = make_patch(game, [find_mod(m) for m in args.mods], patch)
            open(log, 'w').close()
        except PermissionError as e:
            raise Stop(f'{e.filename or patch} is in use: the game is probably still running.',
                       'Close the game. If no window is there: Task Manager, end gow3-probe.exe.', 'Start it again.') from None
        if not os.path.isfile(loader):
            raise Stop(f'{loader} is missing. It puts the mods into the game.',
                       'Virus scanners sometimes remove it, because it loads itself into another program (the game). Look into the '
                       "scanner's history (Windows Security > Virus & threat protection > Protection history) and allow it there.",
                       'If it is not there, download this tool again.')
        env.update(TLMT_PATCH=patch, TLMT_LOG=log, TLMT_DLL=loader)
        command.insert(1, os.path.join(TOOL, 'loader', 'play_windows.py'))
    if args.check:
        print('\n'.join(f'{k}={env[k]}' for k in ('TLMT_PATCH', 'TLMT_LOG', 'TLMT_DLL') if k in env))
        print(subprocess.list2cmdline(command))
        return 0, changed, log
    print('Starting the game ...' if args.mods else 'Starting the game without mods ...', flush=True)
    import ctypes
    began = time.time()
    # (without a console of its own, this one's children would each open a window)
    code = subprocess.call(command, env=env, cwd=port, stdin=subprocess.DEVNULL,
                           creationflags=0 if ctypes.windll.kernel32.GetConsoleWindow() else subprocess.CREATE_NO_WINDOW)
    if code:
        run_log = os.path.join(port, 'analysis', 'tlou', 'launcher-run.log')      # what the port says goes there
        if os.path.isfile(run_log) and os.path.getmtime(run_log) >= began - 2:
            with open(run_log, encoding='utf-8', errors='replace') as f:
                print(f'\nThe end of {run_log}:\n' + ''.join(f.readlines()[-25:]))
    return code, changed, log


def cmd_play(game, args):
    port = args.port or os.environ.get('TLOU_PORT') or os.path.join(os.path.dirname(DATA), PORT)
    start = os.path.join(port, PORT_LAUNCHER if args.launcher else PORT_GAME)
    if not os.path.isfile(start):
        sys.exit(f'{start} not found. Give the port\'s folder with --port.')
    if os.name == 'nt':
        code, changed, log = play_windows(game, args, os.path.abspath(port))
        return code if args.check or not args.mods else what_was_read(changed, log) or code
    if not args.mods:
        print('Starting the game without mods ...', flush=True)
        return subprocess.call([start], cwd=port)
    cache = os.path.dirname(cache_file())
    patch, log, loader = (os.path.join(cache, n) for n in ('mods.patch', 'mods.log', 'tlmods.so'))
    changed = make_patch(game, [find_mod(m) for m in args.mods], patch)
    shutil.copyfile(os.path.join(TOOL, 'loader', 'tlmods.so'), loader + '.tmp')
    os.replace(loader + '.tmp', loader)
    open(log, 'w').close()
    env = dict(os.environ, TLMT_PATCH=patch, TLMT_LOG=log)
    env['LD_PRELOAD'] = ' '.join(x for x in (loader, os.environ.get('LD_PRELOAD')) if x)
    if args.check:
        print(f'TLMT_PATCH={patch}\nTLMT_LOG={log}\nLD_PRELOAD={loader}')
        return 0
    print('Starting the game ...', flush=True)
    code = subprocess.call([start], env=env, cwd=port)
    what_was_read(changed, log)
    return code


def what_was_read(changed, log):
    """Prints what the loader noted about the archives with changes."""
    with open(log, encoding='utf-8', errors='replace') as f:
        seen = f.read().splitlines()
    print('\nWhat the game read:')
    for name in changed:
        print(f'  {name}: ' + ('modded data was read' if f'{name}: modded data read' in seen else
                               'opened, but nothing of it' if f'{name}: opened' in seen else 'not opened'))
    for line in seen:
        if line.startswith('ERROR'):
            print('  ' + line)


# ---- commands ------------------------------------------------------------------------------------------------------

def cmd_paks(game, args):
    text = args.text.lower()
    found = [f for n, f in sorted(game.files.items()) if n.endswith('.pak') and text in short(n).lower()]
    for f in found:
        print(f'{f.size / 1e6:9.1f} MB  {short(f.path)}   ({os.path.basename(f.archive.path)})')
    print(f'{len(found)} paks')


def cmd_list(game, args):
    pak = game.pak(args.pak)
    kinds = {}
    for _, _, kind, _ in pak.items:
        kinds[kind] = kinds.get(kind, 0) + 1
    print(f'{short(pak.source.path)}: {len(pak.pages)} pages, {pak.data_size} bytes of texture data')
    print('  ' + ', '.join(f'{k} {v}' for k, v in sorted(kinds.items(), key=lambda kv: -kv[1])))
    is_dict = '/texturedict1/' in pak.source.path
    print(f'  {"format":<20} {"in pak":>11} {"full size":>11}  {"dictionary":<20} texture')
    for t in sorted(pak.textures(), key=lambda t: t.art_path):
        full, where = (t, None) if is_dict else game.full_size(t)
        print(f'  {t.fmt_name:<20} {t.width:>5}x{t.height:<5} {full.width:>5}x{full.height:<5}  {where or "-":<20} '
              f'{t.art_path}' + ('  [cube]' if t.faces == 6 else ''))


def cmd_find_tex(game, args):
    found = search(game, args.text)
    for key, (w, h, fmt, faces, where, others) in found:
        name = FORMATS[fmt][0] if fmt in FORMATS else f'DXGI {fmt}'
        print(f'{w:>5}x{h:<5} {name:<20} {art_path(key)}' + ('  [cube]' if faces == 6 else ''))
        print(f'{"":12}in {where}' + (f' and {len(others)} more: {", ".join(others[:4])}'
                                      + (', ...' if len(others) > 4 else '') if others else ''))
    print(f'{len(found)} textures')


def file_name(tex):
    base = tex.art_path.rsplit('/', 1)[-1].rsplit('.', 1)[0]
    return re.sub(r'[^\w.-]', '_', base) or 'texture'


def cmd_export_tex(game, args):
    if not args.pak and not args.name:
        sys.exit('Give a pak, or --name with a part of the texture\'s name.')
    texs = []                                            # (texture, where it comes from)
    if args.pak:
        for text in args.pak:
            pak = game.pak(text)
            is_dict = '/texturedict1/' in pak.source.path
            for t in pak.textures():
                if args.name and args.name.lower() not in t.art_path.lower():
                    continue
                full, where = (t, None) if args.resident or is_dict else game.full_size(t)
                texs.append((full, where or short(pak.source.path)))
        out = args.out or dict_name(args.pak[0].replace('\\', '/')) + '_textures'
    else:
        loaded = {}
        for key, (_, _, _, _, where, _) in search(game, args.name):
            if where not in loaded:
                loaded[where] = {t.key: t for t in Pak(game.file(where)).textures()}
            texs.append((loaded[where][key], where))
        out = args.out or re.sub(r'[^\w.-]', '_', args.name) + '_textures'
    texs = list({t.key: (t, w) for t, w in texs}.values())
    if not texs:
        sys.exit('No texture matches.')
    if args.png:
        try:
            import PIL  # noqa: F401
        except ImportError:
            sys.exit('--png needs Pillow: pip install pillow (or leave --png out to get only DDS files)')
    os.makedirs(out, exist_ok=True)
    # textures.json says which game texture each file is; putting edited files back relies on it.
    listing = os.path.join(out, 'textures.json')
    try:
        with open(listing, encoding='utf-8') as f:
            info = json.load(f)
    except (OSError, ValueError):
        info = {}
    names = {}
    for t, _ in texs:
        names.setdefault(file_name(t).lower(), []).append(t.key)
    failed = 0
    for t, where in texs:
        name = file_name(t)
        # The same name twice, here or from an earlier export into this folder: add the game's own hash.
        if len(names[name.lower()]) > 1 or info.get(name, {}).get('key', t.key) != t.key:
            name += '_' + t.cook
        try:
            faces = linear(t)
            with open(os.path.join(out, name + '.dds'), 'wb') as f:
                f.write(dds(t.fmt, t.width, t.height, faces))
            if args.png and t.fmt != 96:                 # (a PNG cannot hold HDR values)
                with open(os.path.join(out, name + '.png'), 'wb') as f:
                    f.write(png_bytes(t, faces))
        except Exception as e:
            failed += 1
            print(f'  FAILED {t.art_path}: {e}')
            continue
        info[name] = {'key': t.key, 'format': t.fmt_name, 'width': t.width, 'height': t.height, 'mips': t.mips,
                      'faces': t.faces, 'from': where}
        print(f'  {name}  {t.width}x{t.height} {t.fmt_name}' + (' cube' if t.faces == 6 else '') + f'  ({where})'
              + ('  HDR: only DDS' if args.png and t.fmt == 96 else ''))
    with open(listing, 'w', encoding='utf-8') as f:
        json.dump(info, f, indent=1, sort_keys=True)
    print(f'{len(texs) - failed} textures in {os.path.abspath(out)}' + (f', {failed} FAILED' if failed else ''))
    return 1 if failed else 0


def cmd_unpack(game, args):
    files = [f for text in args.files for f in game.match(text)]
    files = list({f.path: f for f in files}.values())
    if not files:
        sys.exit('No file matches. Patterns look like "actor50/ellie*" or "vtex1/tips/*".')
    root = os.path.abspath(args.out)
    for f in files:
        dest = os.path.abspath(os.path.join(root, short(f.path)))
        if os.path.commonpath([root, dest]) != root:
            print(f'  left out (outside the output folder): {f.path}')
            continue
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        with open(dest, 'wb') as out:
            for piece in f.archive.blocks(f.number, 0, f.size):
                out.write(piece)
        print(f'  {short(f.path)}  {f.size}')
    print(f'{len(files)} files in {root}')


def main(argv=None):
    ap = argparse.ArgumentParser(prog='tlmt', description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--game', help='the game folder (with eboot.bin)')
    sub = ap.add_subparsers(dest='cmd', required=True, metavar='command')
    p = sub.add_parser('paks', help='find paks (models, levels, dictionaries) by name')
    p.add_argument('text', nargs='?', default='')
    p.set_defaults(func=cmd_paks)
    p = sub.add_parser('list', help='what is in a pak, with its textures')
    p.add_argument('pak', help='a name (ellie), a path (actor50/ellie-tstrm.pak) or a .pak file')
    p.set_defaults(func=cmd_list)
    p = sub.add_parser('find-tex', help='find textures by name in the whole game')
    p.add_argument('text')
    p.set_defaults(func=cmd_find_tex)
    p = sub.add_parser('export-tex', help='export textures as DDS (and PNG)')
    p.add_argument('pak', nargs='*', help='one or more paks; none: search the whole game with --name')
    p.add_argument('--name', help='only textures whose path contains this')
    p.add_argument('-o', '--out', help='output folder (default: <name>_textures)')
    p.add_argument('--png', action='store_true', help='also write PNG (needs Pillow)')
    p.add_argument('--resident', action='store_true', help="the pak's own copy, often 64x64, not the full size")
    p.set_defaults(func=cmd_export_tex)
    p = sub.add_parser('looks', help='characters of the game and the paks they are made of')
    p.add_argument('text', nargs='?', default='')
    p.set_defaults(func=cmd_looks)
    p = sub.add_parser('export-mesh', help='export a character or model with skeleton and textures to .glb (Blender)')
    p.add_argument('model', help='a character (see looks) or any model pak')
    p.add_argument('--with', dest='with_pak', action='append', default=[], metavar='PAK',
                   help='another model on the same rig; can be repeated')
    p.add_argument('--piece', action='append', default=[], metavar='PAK:PIECE', help='of this pak only this piece; can be repeated')
    p.add_argument('--alone', action='store_true', help='only this pak, without hair, backpack and so on')
    p.add_argument('-o', '--out', help='output file (default: models/<name>.glb)')
    p.add_argument('--tex-size', type=int, default=2048, help='largest embedded texture (default 2048)')
    p.add_argument('--no-tex', action='store_true', help='no textures')
    p.add_argument('--all-pieces', action='store_true', help='also pieces the game hides at first (bandages, wounds)')
    p.add_argument('--shadow', action='store_true', help='also the invisible shadow meshes')
    p.set_defaults(func=cmd_export_mesh)
    p = sub.add_parser('make-mod', help='make a mod from edited textures')
    p.add_argument('mod', help='name of the mod (goes to mods/<name>.tlmod), or a path')
    p.add_argument('files', nargs='*', help='edited PNG or DDS files in a folder of export-tex, or that folder: '
                   'then everything in it that differs from the game; and .glb files from Blender')
    p.add_argument('--also', action='append', default=[], metavar='OUTFIT', help='put a character that replaces a whole game '
                   'character into this outfit of it too (ellie-winter); can be repeated; "all": every one')
    p.add_argument('--keep-missing', action='store_true', help='objects missing from a .glb stay as they are in the game '
                   '(default: they are removed from the model)')
    p.add_argument('--keep', action='append', default=[], metavar='PAK[.NUMBER]', help='this missing object stays (or all of a pak)')
    p.add_argument('--piece', action='append', default=[], metavar='PAK:PIECE', help='what the .glb was exported from, when it '
                   'was not everything: only these pieces count as missing')
    p.add_argument('--with', dest='with_pak', action='append', default=[], metavar='PAK', help='also of this pak everything is gone')
    p.add_argument('--texture', action='append', default=[], metavar='NAME=IMAGE', help='any image for the textures of this name (see find-tex)')
    p.add_argument('--add', action='store_true', help='keep what the mod has already')
    p.set_defaults(func=cmd_make_mod)
    p = sub.add_parser('play', help='start the game with mods (its files stay as they are)')
    p.add_argument('mods', nargs='*', help='names or paths of .tlmod files; where two change the same, the last one counts')
    p.add_argument('--port', help='folder of the PC port (default: $TLOU_PORT, or TLOU-Remastered-linux or -windows beside this tool)')
    p.add_argument('--launcher', action='store_true', help="open the port's launcher instead of starting the game directly")
    p.add_argument('--check', action='store_true', help='prepare everything but do not start')
    p.set_defaults(func=cmd_play)
    p = sub.add_parser('unpack', help='copy raw files out of the archives')
    p.add_argument('files', nargs='+', help='path, or pattern in quotes: "actor50/ellie*"')
    p.add_argument('-o', '--out', default='unpacked', help='output folder (default: unpacked)')
    p.set_defaults(func=cmd_unpack)
    args = ap.parse_args(argv)
    return args.func(find_game(args), args) or 0


if __name__ == '__main__':
    try:
        sys.exit(main())
    except BrokenPipeError:
        os._exit(0)
    except Stop as e:
        print(f'\nERROR: {e}', flush=True)
        sys.exit(1)
