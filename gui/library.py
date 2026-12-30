# SPDX-License-Identifier: GPL-2.0-or-later
"""What the app knows without a window: settings, the lists of characters, models and textures, mods, previews."""
import glob
import io
import json
import os
import re
import struct
import sys
import zipfile

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
import tlmt  # noqa: E402


# The AppImage or .exe this runs from, or '' (started from its folder). Its own files cannot be changed, or are
# replaced by a newer version; mods and models are in tlmt.DATA, which modtool.py has set.
BUNDLE = os.environ.get('TLOU_MODTOOL_BUNDLE', '')


def config_dir():
    if os.name == 'nt':
        return os.path.join(os.environ.get('APPDATA') or os.path.expanduser('~'), 'tlou-modtools')
    return os.path.join(os.environ.get('XDG_CONFIG_HOME') or os.path.expanduser('~/.config'), 'tlou-modtools')


def cache_dir():
    return os.path.dirname(tlmt.cache_file())


class Settings(dict):
    """settings.json; missing folders are looked for next to the tool."""

    def __init__(self):
        super().__init__(game_dir='', port_dir='', enabled=[], parts={}, last_open='', last_save='')
        self.path = os.path.join(config_dir(), 'settings.json')
        try:
            with open(self.path, encoding='utf-8') as f:
                self.update(json.load(f))
        except (OSError, ValueError):
            pass
        for key, test in (('game_dir', is_game_dir), ('port_dir', is_port_dir)):
            if not test(self[key]):
                self[key] = next((d for d in folders_near() if test(d)), '')

    def save(self):
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        with open(self.path + '.tmp', 'w', encoding='utf-8') as f:
            json.dump(self, f, indent=2)
        os.replace(self.path + '.tmp', self.path)


def folders_near():
    """The folders beside the tool, and what TLOU_GAME and TLOU_PORT say."""
    out = [os.environ.get(k, '') for k in ('TLOU_GAME', 'TLOU_PORT')]
    home = os.path.expanduser('~')
    near = [os.path.dirname(os.path.abspath(BUNDLE)), os.path.dirname(tlmt.DATA)] if BUNDLE else [os.path.dirname(ROOT)]
    for folder in dict.fromkeys(near):
        if BUNDLE and folder in (home, os.path.dirname(folder)):     # (not everything somebody has)
            continue
        try:
            out += sorted(e.path for e in os.scandir(folder) if e.is_dir() and not e.name.startswith('.'))
        except OSError:
            pass
    return out


def is_game_dir(path):
    return bool(path) and os.path.isfile(os.path.join(path, 'eboot.bin')) and os.path.isdir(os.path.join(path, tlmt.MAIN))


def is_port_dir(path):
    return bool(path) and os.path.isfile(os.path.join(path, tlmt.PORT_GAME))


# ---- the lists ------------------------------------------------------------------------------------------------------

def load_index(game, progress=lambda what, i, n: None):
    """{'models': {name: {'path', 'pieces'}}, 'characters': tlmt.cast's, 'textures': {name: {'key', 'fmt', 'size', 'paks'}}}"""
    tlmt.on_progress = progress
    try:
        cast, found = tlmt.cast(game), tlmt.texture_index(game)
    finally:
        tlmt.on_progress = None
    textures, models = {}, {k: m for k, m in cast['models'].items() if m['pieces']}
    for key, (w, h, fmt, faces, path, others) in sorted(found.items()):
        plain = name = tlmt.texture_name(key)
        n = 2
        while name in textures:                            # (different textures can share a file name)
            name, n = f'{plain} ({n})', n + 1
        paks = [tlmt.pak_stem(p) for p in [path, *others] if not p.startswith('texturedict1/')]
        textures[name] = {'name': plain, 'key': key, 'fmt': fmt, 'size': (w, h), 'faces': faces,
                          'paks': sorted(dict.fromkeys(paks), key=lambda p: (p not in models, p))}
    for c in cast['characters']:
        c['also'] = ' '.join(sorted({p for p, _ in all_pieces(c['tree'])}))[:3000].lower()
    return {'models': models, 'characters': cast['characters'], 'textures': textures}


def all_pieces(tree):
    if isinstance(tree, list):
        return [tree[:2]]
    return [x for kid in tree.get('all') or tree['one'] for x in all_pieces(kid)]


def of_model(name, model):
    """A single model as a character: its pieces can be switched."""
    return {'id': name, 'title': name, 'human': False, 'tree': {'all': [{'all': [[name, p]]} for p in model['pieces']]}}


def characters_with(index, paks):
    """The characters that show one of these models, those with the most of them first."""
    paks, out = set(paks), []
    for c in index['characters']:
        if any(p in c['also'] for p in paks):
            shown = {p for p, _ in tlmt.chosen(c['tree'])}
            if shown & paks:
                out.append((-len(shown & paks) / len(shown | paks), len(out), c))
    return [c for _, _, c in sorted(out, key=lambda x: x[:2])]


# ---- mods -----------------------------------------------------------------------------------------------------------

def mods_dir():
    return os.path.join(tlmt.DATA, 'mods')


class Mod:
    """mods/<name>.tlmod"""

    def __init__(self, name):
        self.name, self.file = name, os.path.join(mods_dir(), name + '.tlmod')
        self.textures, self.meshes, self.error = [], [], ''
        self.stamp = int(os.path.getmtime(self.file))
        try:
            with zipfile.ZipFile(self.file) as z:
                listing = json.loads(z.read('mod.json'))
            if listing.get('format') != tlmt.MOD_FORMAT:
                raise ValueError('made by a newer version of this tool')
            self.textures, self.meshes = listing['textures'], listing.get('models', [])
        except (ValueError, KeyError, OSError, zipfile.BadZipFile) as e:
            self.error = str(e) or type(e).__name__

    @property
    def usable(self):
        return not self.error

    def models(self):
        """Names of the changed models."""
        return list(dict.fromkeys(tlmt.pak_stem(p) for m in self.meshes for p in m['paks']))

    def summary(self):
        lines = []
        for m in self.meshes:
            names = [tlmt.pak_stem(p) for p in m['paks']]
            lines.append('model    ' + names[0] + (f'  (+ {", ".join(names[1:])})' if len(names) > 1 else ''))
        return lines + ['texture  ' + t['name'] for t in self.textures]


def list_mods():
    if not os.path.isdir(mods_dir()):
        return []
    names = [e.name[:-6] for e in os.scandir(mods_dir()) if e.is_file() and e.name.endswith('.tlmod')]
    return [Mod(n) for n in sorted(names, key=str.casefold)]


def conflicts(mods):
    """Sentences about enabled mods that change the same things (the later one wins)."""
    out = []
    for i, a in enumerate(mods):
        for b in mods[i + 1:]:
            keys = {t['key'] for t in a.textures}
            what = [n for n in b.models() if n in a.models()] + [t['name'] for t in b.textures if t['key'] in keys]
            if what:
                more = f' and {len(what) - 2} more' if len(what) > 2 else ''
                out.append(f'“{b.name}” overrides parts of “{a.name}” ({", ".join(what[:2])}{more})')
    return out


def exclusive(a, b):
    """True when both edit the same model."""
    return bool(set(a.models()) & set(b.models()))


def valid_name(text):
    return re.sub(r'-+', '-', re.sub(r'[^A-Za-z0-9._-]+', '-', text.strip())).strip('-.')


# ---- previews -------------------------------------------------------------------------------------------------------

class Patches:
    """The changes of some mods, for looking at things as the game will show them."""

    def __init__(self, files):
        self.textures, self.meshes = {}, {}
        for f in files:
            textures, models = tlmt.read_mod(f)
            for entry, faces in textures:
                self.textures[entry['key']] = (entry, faces)
            for paks, meshes in models:
                for where in paks:
                    self.meshes[where] = meshes

    def pak(self, pak):
        where = tlmt.short(pak.source.path)
        if where not in self.meshes:
            return pak
        return tlmt.Pak(tlmt.ChangedFile(pak.source, tlmt.write_meshes(pak, self.meshes[where])))


class Library:
    """Reads models and textures for the preview (one thread at a time)."""

    def __init__(self, game_dir):
        self.game, self.images = tlmt.Game(game_dir), {}

    def image(self, tex, size, patches=None):
        """The texture `tex` of a model at up to `size` pixels, as an RGBA array."""
        changed = patches and patches.textures.get(tex.key)
        key = (tex.key, size)
        if not changed and key in self.images:
            return self.images[key]
        if changed:
            entry, faces = changed
            for i in range(entry['mips']):
                w, h = max(1, entry['width'] >> i), max(1, entry['height'] >> i)
                if max(w, h) <= size:
                    break
            im = tlmt.picture(entry['format'], w, h, faces[0][i])
        else:
            im = tlmt.largest_mip(self.game.full_size(tex)[0], size)
        im = np.asarray(im.convert('RGBA'))
        if not changed:
            if len(self.images) > 60:
                self.images.clear()
            self.images[key] = im
        return im

    def texture(self, entry, patches=None, size=2048):
        """(RGBA array, info dict, Texture) of an entry of the list."""
        where = tlmt.texture_index(self.game)[entry['key']][4]
        if where.startswith('texturedict1/'):
            tex = self.game.dictionary(tlmt.MAIN + where)[entry['key']]
        else:
            tex = tlmt.load_textures(self.game, [entry['key']])[entry['key']]
        if tex.fmt not in tlmt.FORMATS:
            raise ValueError(f'{tex.fmt_name} cannot be shown')
        if tex.faces != 1 or tex.fmt == 35:                # (a cube map, or 16 bits per channel)
            from PIL import Image
            data = tlmt.png_bytes(tex, tlmt.linear(tex))
            if not data:
                raise ValueError(f'{tex.fmt_name} cannot be shown')
            pixels = np.asarray(Image.open(io.BytesIO(data)).convert('RGBA'))
        else:
            pixels = self.image(tex, size, patches)
        return pixels, {'size': f'{tex.width} x {tex.height}', 'format': tex.fmt_name, 'mips': tex.mips}, tex

    def model(self, wanted, patches=None, size=1024, stop=lambda: False):
        """{'parts': [draw parts], 'images', 'info'} of [(path, pieces or None for all), ...]. A part: interleaved
        position, normal, UV of its triangle corners (float32 x 8), colour, image index or None, alpha mode."""
        parts, images, number = [], [], {}
        info = {'triangles': 0, 'materials': [], 'textures': []}
        for path, pieces in wanted:
            pak = tlmt.Pak(self.game.file(path))
            if patches:
                pak = patches.pak(pak)
            materials, resident = tlmt.read_materials(pak), {t.key: t for t in pak.textures()}
            for m in tlmt.read_submeshes(pak):
                if stop():
                    return None
                if pieces is not None and m.piece not in pieces or tlmt.SHADOW in m.material:
                    continue
                tri = m.tris.reshape(-1, 3).astype(np.int64)
                tri = tri[(tri[:, 0] != tri[:, 1]) & (tri[:, 1] != tri[:, 2]) & (tri[:, 0] != tri[:, 2])]
                if not len(tri):
                    continue
                corner, s = tri.ravel(), m.streams
                mat = materials.get(m.material, {'textures': [], 'params': {}, 'options': set()})

                def slot(names):
                    t = next((resident.get(key) for sl, key in mat['textures'] if sl in names), None)
                    return t if t and t.faces == 1 and t.fmt in tlmt.FORMATS else None
                color, alpha = slot(tlmt.COLOR_SLOTS), slot(tlmt.ALPHA_SLOTS)
                uvs = [x for x in tlmt.UV_SEMANTICS if x in s]
                uv = np.zeros((m.vertices, 2), 'f')
                if uvs:
                    k, scale = tlmt.uv_mapping(mat, 'COLOR_1_COLOR_MAP' if color else 'TRANSPARENCY', len(uvs))
                    uv = s[uvs[k]][:, :2] * np.array(scale, 'f')
                n = s[tlmt.SEM_NORMAL][:, :3] if tlmt.SEM_NORMAL in s else np.zeros((m.vertices, 3), 'f')
                data = np.concatenate([s[tlmt.SEM_POS][:, :3], n, uv], 1).astype('<f4')[corner]
                which = None
                if color or alpha:
                    key = (color and color.key, alpha and alpha.key)
                    if key not in number:
                        try:
                            im = self.image(color, size, patches) if color else None
                            if alpha:
                                a = self.image(alpha, size, patches)[..., 1]
                                im = merge_alpha(im if im is not None else np.full(a.shape + (4,), 128, np.uint8), a)
                            else:
                                im = im.copy()
                                im[..., 3] = 255
                            number[key] = len(images)
                            images.append(im)
                        except (ValueError, OSError):
                            number[key] = None
                    which = number[key]
                tint = (mat['params'].get('g_colorTint1') or [1, 1, 1])[:3]
                bright = (mat['params'].get('g_colorBrightness1') or [1])[0]
                factor = [min(1.5, max(0.0, c * bright)) for c in tint] if len(tint) == 3 else [1, 1, 1]
                bump, slots = None, tlmt.game_look(mat)[0]
                normal = slots['normal'] and resident.get(slots['normal'][1])
                if normal and uvs and normal.faces == 1 and normal.fmt in tlmt.FORMATS and \
                        tlmt.uv_mapping(mat, 'NORMAL_1_NORMAL_MAP', len(uvs)) == (k, scale):
                    if normal.key not in number:
                        try:
                            number[normal.key] = len(images)
                            images.append(self.image(normal, size, patches))
                        except (ValueError, OSError):
                            number[normal.key] = None
                    bump = number[normal.key]
                parts.append({'data': data, 'image': which, 'factor': factor, 'normal': bump,
                              'mode': ('blend' if tlmt.cutout(mat) is None else 'mask') if alpha else 'solid'})
                info['triangles'] += len(tri)
                info['materials'].append(m.short)
                info['textures'] += [key for _, key in mat['textures']]
        return {'parts': parts, 'images': images, 'info': info}


def merge_alpha(im, a):
    from PIL import Image
    h, w = max(im.shape[0], a.shape[0]), max(im.shape[1], a.shape[1])
    if im.shape[:2] != (h, w):
        im = np.asarray(Image.fromarray(im).resize((w, h)))
    if a.shape != (h, w):
        a = np.asarray(Image.fromarray(a).resize((w, h)))
    im = im.copy()
    im[..., 3] = a
    return im


# ---- files from Blender ---------------------------------------------------------------------------------------------

def glb_objects(path):
    """Names of the mesh objects in a .glb (quick: only its JSON part is read), and that part."""
    with open(path, 'rb') as f:
        head = f.read(20)
        if head[:4] != b'glTF':
            raise ValueError('This is not a .glb file (in Blender: Export > glTF 2.0, format glTF Binary).')
        doc = json.loads(f.read(struct.unpack_from('<I', head, 12)[0]))
    return [n.get('name', '') for n in doc.get('nodes', []) if 'mesh' in n], doc


def images_on_model(doc):
    """Names of the images in a .glb that a face of it shows (not those of left-over materials)."""
    out = []
    for n in {p['material'] for n in doc.get('nodes', []) if 'mesh' in n for p in doc['meshes'][n['mesh']]['primitives']
              if 'material' in p}:
        m = doc['materials'][n]
        for ref in (m.get('pbrMetallicRoughness', {}).get('baseColorTexture'), m.get('normalTexture')):
            source = ref and doc['textures'][ref['index']].get('source')
            if source is not None:
                out.append(doc['images'][source].get('name') or f'image {source}')
    return list(dict.fromkeys(out))


def images_beside(path, doc, names):
    """(whether fit_character.py made this .glb, [the images it saved for it])"""
    labels = [re.match(r'new_character(?: ([\w-]+))?', m.get('name', '')) for m in doc.get('materials', [])]
    labels = [x[1] or '' for x in labels if x]
    here = os.path.dirname(os.path.abspath(path))
    found = []
    for folder in [here] + [os.path.join(here, 'new_textures', x) for x in labels] + [os.path.join(here, x) for x in labels if x]:
        found = found or [f for f in sorted(glob.glob(os.path.join(glob.escape(folder), '*.png')))
                          if os.path.splitext(os.path.basename(f))[0] in names]
    return bool(labels), found if labels else []


def seen_by_game():
    """({archives whose changed parts the game has read}, [problems]) from the loader's log of this run."""
    try:
        with open(tlmt.cache_file('mods.log'), encoding='utf-8', errors='replace') as f:
            lines = f.read().splitlines()
    except OSError:
        return set(), []
    return {x.split(':')[0] for x in lines if x.endswith(': modded data read')}, [x for x in lines if x.startswith('ERROR')]
