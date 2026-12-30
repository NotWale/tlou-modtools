# tlmt: modding tool for The Last of Us Remastered (PC recompilation)

Two-way 3D model exporter/importer, texture editor, and Blender modding tool for The Last of Us Remastered (PS4 / PC Port).
This is built for the Linux Port (unreleased) and the Windows version (new: tested under Wine, not yet on a real Windows PC) of The Last of Us Remastered by [ravencaio](https://github.com/ravencaio/tlou-remastered-pc).
Tested with port version 0.7.0 and the game with update 1.11.

**The normal, unmodified port is all you need.** There is no moddable version of it: this tool brings its own mod loader, which
is only there while the game runs. So mods load when you start the game from this tool (**Launch Game**, or `play`); started on
its own, the game is unmodded.

## The app

![Main Window View](screenshots/MainView.png)

**Windows** (10 version 1903 or newer): download `TLoU_Mod_Tool-<version>.exe` from the releases and start it. Nothing has to be
installed. Your mods and models are in `Documents\TLoU Mod Tool`, or beside the .exe if you make a folder `mods` there.

**Linux**: download `TLoU_Mod_Tool-<version>-x86_64.AppImage`, make it executable (`chmod +x`, or in the file's properties) and
start it. It needs a desktop from about 2022 or newer. Your mods and models are in `TLoU Mod Tool` in your documents folder, or
beside the AppImage if you make a folder `mods` there. Or start this folder as it is:

```
bash modtool.sh
```

The first start of `modtool.sh` downloads Qt, numpy and Pillow into `~/.local/share/tlou-modtools` (on Arch it uses your packages when they are
there: `sudo pacman -S pyside6 python-numpy python-pillow`), and puts **TLoU Mod Tool** into the application menu. After that it
reads the game once to make its lists, which takes a few seconds. The game and the port are found beside this folder; **Edit >
Folders** changes that:

```
CUSA00552/                  the game, with the update in it (eboot.bin, build/), or beside it in CUSA00552-patch/
TLOU-Remastered-linux/      the PC port (TLOU-Game; on Windows TLOU-Remastered-windows/ with TLOU Game.exe)
tlou-modtools/              this tool
```

- **Characters**: everybody the game shows, enemies and passers-by too. Parts can be switched off, or swapped with the arrows for
  the others the game picks at random (**Shuffle**: another mix). **+ Add a part** puts any other model on.
- **Models** and **Textures**: everything else. Each tab has its own search.
- Drag turns the model, right drag moves it, the wheel zooms, a double-click resets. *Textures* and *Mods* below it show the model
  with or without its textures and normal maps, and with the mods that are switched on.
- **Save as .glb** saves what is on the stage, in one file with one skeleton, for Blender.
- **Import edited .glb** (or drop the file on the window) makes a mod out of it. It asks which mod it goes into, and lists the
  parts that are missing in the file: those switched on are removed in the game too. Your own images and normal maps come along
  by themselves. A new character can go into the other outfits of the old one as well.
- **Replace image** does the same for a texture; the image may have any name and size. *Save as .png* / *.dds* saves the game's.
- **My mods**: switch on what you want to play with. Two mods that edit the same model cannot be on together. A `.tlmod` from
  somebody else: **File > Install .tlmod**, or drop it on the window.
- **Launch Game** (F5) starts the port with those mods; the line beside it says when the game has read them. **File > Open the
  port's launcher** goes through the launcher instead.
- When something does not work, the app says what is wrong and what to do about it, step by step, with the menus in Blender.

Settings are in `~/.config/tlou-modtools`, lists, small pictures and logs in `~/.cache/tlou-modtools`. **Edit > Log of the last
game run** shows what the port wrote. On Windows they are in `%APPDATA%\tlou-modtools` and `%LOCALAPPDATA%\tlou-modtools`.

Without `modtool.sh`, the AppImage or the .exe: `pip install PySide6-Essentials numpy pillow`, then `python modtool.py`.

**Virus scanners on Windows** may complain: to show the game the mods, the tool loads `loader/tlmods.dll` into the running game,
and that is also what some malware does to other programs. The source is `loader/tlmods_win.c` and `loader/play_windows.py`. If the
file disappears, allow it in the scanner's history; the app tells you when it is missing.

Everything the app does goes through `tlmt.py`, which also works alone:

## The command line

It reads the game's `.psarc` archives directly: nothing has to be unpacked, and the game files are never changed.
Needs Python 3.8+ with numpy, and Pillow for PNG: `pip install numpy pillow` (Arch: `sudo pacman -S python-numpy python-pillow`).
On Windows write `python` instead of `python3`.

The game folder is found by itself when it is `CUSA00552` beside this folder; otherwise use `--game <folder>` before the
command, or set `TLOU_GAME`.

```
python3 tlmt.py paks ellie                          # paks whose name contains "ellie"
python3 tlmt.py list ellie                          # the textures of a pak
python3 tlmt.py export-tex ellie --png              # all of them, full size, into ellie_textures/
python3 tlmt.py find-tex joel-head-color            # search every texture of the game
python3 tlmt.py export-tex --name joel-head --png   # export by texture name
python3 tlmt.py unpack "actor50/ellie*"             # raw files
```

- `.dds`: the game's own pixels with all mips, not converted. `.png`: the largest mip, for editing.
- `textures.json` in the output folder says which game texture each file is. Keep it: `make-mod` needs it.
- Many textures are stored upside down (text on posters is mirrored top to bottom). They are exported as stored: edit them that way.
- Normal maps in BC5 store only red and green; the PNG's blue is calculated for viewing.
- `-remap` textures are 16 bits per channel, and so are their PNGs. Edit them only in a program that keeps 16 bits.
- Cube maps (reflections) become one DDS, and a PNG with the six faces side by side: +X -X +Y -Y +Z -Z.
- Lightmaps are HDR (BC6H) and exported as DDS only.
- The first `find-tex` or `--name` makes a list of all textures (some seconds), kept in `~/.cache/tlou-modtools`.

## Edited textures in the game

```
python3 tlmt.py make-mod smiley ellie_textures                     # everything you changed in that folder
python3 tlmt.py make-mod smiley ellie_textures/ellie-shirt-color.png   # or only certain files
python3 tlmt.py play smiley                                        # start the game with it
python3 tlmt.py play smiley other-mod                              # several; where two change the same, the last counts
python3 tlmt.py play smiley --launcher                             # through the port's launcher
python3 tlmt.py play                                               # without mods
```

- Save edited PNGs under the same name in the same folder. Another size is resized to the game's.
- The mod is `mods/<name>.tlmod`, a few MB. Neither the game nor the port is changed or copied: `loader/tlmods.so`
  (Windows: `tlmods.dll`) is loaded with the port and puts the changed bytes into what it reads. Starting the game without `play` is unmodded.
- All copies of a texture are changed: every world's dictionary, every model variant, and the small versions for far away.
- After the game closes, `play` says which archives the modded data was read from.
- PNG works for BC1, BC3, BC4, BC5 and BGRA textures. For `-remap`, BC7, lightmaps and cube maps edit the DDS, with the same
  format, size and number of mips.
- `play` looks for the port in `TLOU-Remastered-linux` (or `-windows`) beside this folder; otherwise `--port <folder>`.
- To build the loader yourself: `gcc -O2 -shared -fPIC -o loader/tlmods.so loader/tlmods.c -ldl`; for Windows with MinGW, the
  command is at the top of `loader/tlmods_win.c`. `./build.sh` makes the AppImage and the Windows .exe in `dist/`,
  both on Linux (`./build.sh appimage` or `./build.sh windows`: only one). The version is in `build/version.txt`.

## Models for Blender

```
python3 tlmt.py looks joel               # characters, and the paks they are made of
python3 tlmt.py export-mesh ellie        # the whole character: models/ellie.glb
python3 tlmt.py export-mesh hunters-03   # an enemy, with the parts the game would pick first
python3 tlmt.py export-mesh baseball-bat # or any other model pak (search with: paks bat)
```

- Blender: File > Import > glTF 2.0. One object per material, one armature with the game's bone names, weights and textures.
- A character of the list comes with its hair, backpack, jacket and so on. `--alone` exports only its own pak, `--with PAK` adds
  another one, `--piece PAK:PIECE` takes only that piece of a pak, `--all-pieces` adds what the game hides at first (Joel's
  bandages).
- `--tex-size 4096` for larger embedded textures (default 2048), `--no-tex` for none.
- Keep the object names, and when exporting from Blender tick Data > Mesh > Attributes: that keeps the game's vertex numbers
  (`_TLMT_VID`), so that putting the model back finds what was changed.
- The normal maps in the .glb have green flipped for Blender. For texture mods edit the files of `export-tex` instead.
- Hair and cloth are simulated in the game; here they follow the nearest body joint.
- Clothes with frayed edges are cut out in Blender (*Dithered*); only glass, lashes and the like are blended, as in the game.
- Enemies are put together from kits of parts. The game has no names for most of them: they are called after their list.
- Not yet: level geometry.

## Edited models in the game

```
python3 tlmt.py make-mod mymod models/my-edit.glb                  # a model edited in Blender
python3 tlmt.py make-mod mymod models/my-edit.glb my_images        # with images named like the game's textures
python3 tlmt.py play mymod
```

- Blender: File > Export > glTF 2.0, format glTF Binary, **Data > Mesh > Attributes ticked**. Keep the names of the objects.
- **Textures**: images in the .glb that differ from the game's go into the mod. Paint over a game texture, or give the object
  materials of your own (Image Texture into *Base Color*, and a normal map if you have one). When several materials were joined
  into one game object, their images are put together on one sheet of the size of the game's texture: only the part of each image
  that lies on the model, and more pixels for what covers more of it. Images of left-over materials are not used. Export with
  Data > Material > Images "Automatic". Images given as files with the same names go first.
- Normal maps: green up, as Blender and glTF have it (the tool turns it for the game). The preview in the app shows them. Some are
  shared with another model of the game, which then gets the new one too; the tool says so.
- Lines in the output that start with `!` are things that will not look right, and why.
- Weights on hair or cloth bones that the part does not have go to the bone these hang on. Single vertices without weights take
  those of their neighbours.
- When something does not work, the message says what to do in Blender, step by step.
- Moving vertices always works. New or changed meshes must have a game object's name (join them into one, or rename); they need
  bone weights and a UV map. An object that is missing in the .glb is removed from the model (`--keep-missing`: it stays).
- New meshes use the room that replaced and removed ones leave: about 12000 to 14000 vertices when a whole character like Ellie or
  Tess is replaced. When it is too much, the tool says how many fit and which Ratio to give the Decimate modifier. When the shadow
  does not fit, it gets a simpler one.
- Hair and backpacks are shared by several outfits, so an edit shows on all of them; the tool lists them.
- An edit also goes into other paks that have exactly the same model.
- Kits are shared by many enemies: an edited head shows on everybody who has it. Parts of a kit that are not in the .glb stay.
- `--add` keeps what the mod has already. `--texture NAME=IMAGE` puts any image into the textures of
  that name (`find-tex`).

## Replacing a whole character

![Replace Ellie with Pingu mod](screenshots/PinguMod.png)

1. In the app, save the game character you want to replace (**Save as .glb**; or `python3 tlmt.py export-mesh ellie`).
2. Blender, new file, delete everything. Import that .glb, then the new character with its own skeleton. Save the .blend.
3. Select all meshes of the new character. Scripting tab > Open > `blender/fit_character.py` > Run. It moves the character onto the
   game's joints, keeps its materials, gives it the name of the game object it replaces, and saves a .glb beside the .blend.
4. In the app: **Import edited .glb**, and choose whether it also goes into the other outfits. On the command line:
   `python3 tlmt.py make-mod mymod <the .glb> --also all` (or name an outfit: `--also ellie-winter`).

- Bone names of Source (both kinds), Mixamo, Unreal and XNALara are known; others go into STYLES at the top of the script.
- Human proportions are fitted joint by joint. Others (short legs, long arms) keep their shape and get new weights: SHAPE at the top
  of the script.
- Of several versions of a part (eyes, eyes2) the first is used.
- See-through hair and lashes: the script picks an object of the game that can have holes when there is one. Otherwise they
  get visible edges.
- With ONE_IMAGE = True the script puts all textures on one image and saves it as PNG, to paint on it before the import.
- Faces do not move, and things that hang on the game character (weapons in the hand, for example) stay where its body was.

**A model without bones** gets the weights of the character it stands on with `blender/copy_weights.py`. That script does not move
anything: hands and feet must already lie exactly on the game character's, or they turn around the wrong point. A character that has
its own skeleton belongs into `fit_character.py`, freshly imported.

**Two characters of the game**: with both .glb files in the scene and a mesh of one selected, `fit_character.py` puts that one onto
the skeleton of the other, for mixing their parts.

How the files are built: [FORMAT.md](FORMAT.md).

> **No game files are included.** You need your own decrypted dump of The Last of Us Remastered with update 1.11 merged into it, or in its own
> folder beside it.
> Not affiliated with Sony Interactive Entertainment or Naughty Dog.
