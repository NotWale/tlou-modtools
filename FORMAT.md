# Format notes (The Last of Us Remastered, CUSA00552 with update 1.11)

The engine formats are those of Uncharted: The Nathan Drake Collection; see FORMAT.md of uncharted-trilogy-modtools for
paks, geometry and skeletons. Only what is different or new is here.

## Archives (.psarc)
Version 1.4, zlib, 64 KiB blocks, big-endian. Table entry, 30 bytes: 16 MD5, u32 first block, u40 size, u40 offset.
The MD5 is that of the file's name and is the only safe way to find its entry: patch.psarc is sorted by it, the others follow
the list. Then u16 stored size per block; 0 = a whole block, not compressed. File 0 is the list of names: relative and one per line
in the disc archives, from the game folder and NUL-separated in `patch.psarc`.

- `build/ps4/main/*.psarc`: names are below `build/ps4/main/` (`bin.psarc`: below `build/ps4/main/bin/`, seen from the
  names in patch.psarc). `patch.psarc` goes over all of them; it has no texture dictionaries.
- The texture dictionaries are stored uncompressed (every block except the last one), so a texture of the same size can
  be replaced in place.

## Paks
Model paks `actor50/<name>-tstrm.pak`, levels `pak32/<name>-tstrm.pak`, dictionaries `texturedict1/<world>-tstrm.pak`
(also `-tstrm-1.pak`). Magic 0x00000A79, dictionaries 0x00010A79.

## Textures (VRAM_DESC)

- Model and level paks have copies up to 64x64. The full size is in a dictionary, found by the cooked path; there is no
  TextureDictionaries.csv. One texture can be in several dictionaries: the pixels are the same, only the unused padding of
  small mips differs (250 of 10264 compared).
- 1274 textures larger than 64x64 are in no dictionary, only whole in the model pak (Joel's head, shirt and arms) or
  level pak (lightmaps). Each model variant has its own copy.
- DXGI formats: 71/72 BC1, 77/78 BC3, 80 BC4, 83 BC5, 87/91 BGRA8, 99 BC7, 35 R16G16 (`-remap`), 96 BC6H (lightmaps).
- Cube maps: every mip has 8 slices, 6 faces and 2 unused.

Checked: the data size of all 175168 textures in all model and level paks and dictionaries is what this layout gives.

## Changing an archive without copying it
The port reads archives with plain `open`, `pread`, `read`, `lseek` and `fstat` (gow3_pc/src/runtime_file.c). tlmods.so answers
these for a modded archive from a list of extents (original or new bytes; format in loader/tlmods.c). On Windows
tlmods.dll does the same for `_open`, `_read`, `_lseeki64`, `_fstat64`, `_stat64` and `ReadFile` in the import table of
gow3-probe.exe, and knows the archives by volume serial number and file index.

- Changed bytes in uncompressed blocks (the dictionaries): replaced where they are.
- Changed bytes in a compressed file: the file's table entry points past the archive's old end, where its blocks follow each
  other again: unchanged ones as references to the original, changed ones compressed anew. The stored sizes in the block
  table are updated; the number of blocks stays the same, so nothing else moves.

## Models (GEOMETRY_1 in actor50 paks)
As in Uncharted, except:

- Submesh record (0x88 bytes): 0x1C vertices, 0x20 indices, 0x24 streams (each 4 bytes earlier than there).
  Name: `<piece>|<groups>|<mesh>|<shape>_partition0`. The piece is a FOREGROUND_SECTION_2 item of the pak.
- Stream semantics: 0 position, 1 UV set 0, 12 UV set 1, 11 UV set 2, 2 normal, 3 tangent, 4 float3 vertex colour (not exported).
- Material record (0x48 bytes): 0x10 options (names, count at 0x30), 0x20 parameters (count at 0x34), 0x28 textures (count
  at 0x38). The options are the shader's: a texture uses its UV 1 unless `COLOR_1_COLOR_MAP_USE_UV2` and the like is there;
  `UV_n_USE_SET_k` says which UV set that is (else 0), `UV_n_APPLY_SCALE` multiplies it by `g_uvScale<n>`.
- See-through: `TRANSPARENCY_ALPHA_BLEND` is real blending (glass, lashes); without it the alpha map only cuts holes
  (threshold `g_cutoffThreshold` with `TRANSPARENCY_CUTOFF_THRESHOLD`, else taken as 0.5). Most are of the second kind.
- Skeletons: JOINT_HIERARCHY as in Uncharted, but the block in it starts 04 01 48 41. They are in paks of their own
  (`<name>-skel`), found by the id at FOREGROUND_SECTION_2 +0x28.

Checked: all 2337 models and 1596 skeletons parse. For 3 models no pak has the skeleton. Level geometry (pak32) is another kind.

## Characters (bin/dc1/looks/*.bin)
Compiled scripts: "00CD", at 0x14 u32 entries, u32 offset of the entries (u32 name hash, u32 type hash, u64 offset). Type
0xA399FA92 is a look: +0 name, +4 skeleton pak, +0x10 its parts (ptr to: ptr to array of pointers, u64 count), +0x20 the
paks it loads (ptr to: u64 count, ptr to name hashes). Part: +4 piece, +0x24 bit 0 = hidden at first. Hash: CRC-32
0x04C11DB7, not reflected, starting at 0. Enemies are put together from random parts of kits (see Parts, at the end).

## Writing meshes
Counts are in the submesh record (+0x1C vertices, +0x20 indices), stream sizes in the stream entries (+4), the number of
influences in the skin (+4). The arrays can lie anywhere in the pages: the pointer's value is the offset, and byte 2 of its
entry in the pointer table the page. A removed mesh keeps 3 vertices and one empty triangle; next to a
new mesh these are moved, so that the room is not cut into pieces (Ellie: 12000 instead of 5600 vertices in one mesh). Ellie's outfits have the same
skeleton, so a mesh with its weights fits all of them.

### Parts

A part: +0 name, +4 name of a piece (0: a group), +0x10 the parts of a group (ptr to: ptr to array of pointers, u64 count),
+0x20 flags (0x02000000: the game picks one of the group, else all are shown), +0x24 flags (1: hidden at first, like wounds).
Groups nest. The names are hashes; few looks have a name that occurs anywhere in the game's files.
