<p align="center"><img src="docs/media/logo.png" alt="Sonic &amp; All-Stars Racing Transformed Transformed" width="640"></p>

<h1 align="center">Sonic & All-Stars Racing Transformed: Transformed</h1>

<p align="center">
<b>Sonic &amp; All-Stars Racing Transformed, running natively on modern 64-bit iPhones</b><br>
with the console version's racers, tracks and events, and a rebuilt look.
</p>

<p align="center"><a href="#before-and-after">Before and after</a> · <a href="#whats-new">What's new</a> · <a href="#how-it-works">How it works</a> · <a href="#whats-in-this-repository">Repository</a> · <a href="#legal">Legal</a></p>

> **This is source code only.** No game files are included, and none will be provided. There is no app to download here.

The mobile game was made for 32-bit devices and doesn't run on current iPhones. This project translates its original code to native 64-bit code ahead of time
(static recompilation, not emulation), then builds on top of it: content from the console version, new lighting and effects, and a lot of fixes.

## Before and after

Left: the mobile game at its original quality. Right: SASRT+. Each pair is the same recorded drive, played back in both versions.

### Seasonal Shrines
![Seasonal Shrines before and after](docs/media/seasonal-shrines.gif)

### Graffiti City
![Graffiti City before and after](docs/media/graffiti-city.gif)

### Dragon Canyon
![Dragon Canyon before and after](docs/media/dragon-canyon.gif)

### Ocean View
![Ocean View before and after](docs/media/ocean-view.gif)

<details>
<summary><b>More tracks: Adder's Lair, Galactic Parade, OutRun Bay</b></summary>

### Adder's Lair
![Adder's Lair before and after](docs/media/adders-lair.gif)

### Galactic Parade
![Galactic Parade before and after](docs/media/galactic-parade.gif)

### OutRun Bay
![OutRun Bay before and after](docs/media/outrun-bay.gif)

</details>

## What's new

### Content
- **8 more tracks**, 21 in total: Temple Trouble, Chilly Castle, Burning Depths, Shibuya Downtown, Samba Studios, Graveyard Gig, Dream Valley and Rogue's Landing
- **The mobile game's own tracks rebuilt** with console and PC scenery, textures and lighting
- **9 more racers from the console roster**: AiAi, Alex Kidd, Beat, Gilius, MeeMee, NiGHTS, Pudding, Reala and Vyse
- **6 custom racers** with their own stats and voices: Rouge, Cream, Silver, Blaze, Espio and Vector
- **Better models for the existing racers and their vehicles**
- **Console Grand Prix cups**, plus a mirrored version of each
- **A 58-event World Tour** built from the console chapters, with the mobile game's own tour still playable
- **Quick Race**, console-quality audio, and rivals whose upgrades match the difficulty

### Graphics
- Real-time sun shadows and ambient occlusion
- PC-style lighting, colour grading and bloom
- New water with swells, wakes and spray
- Normal maps on track surfaces, fuller foliage, and lit, glossy karts
- HDR on displays that support it
- Seasons that change by lap on Seasonal Shrines, and weather that changes by lap on Chilly Castle

### Playing on a modern phone
- 30, 40, 60 or 120 FPS, with physics running at 60 steps a second instead of 30
- Ultrawide support, with the race display laid out for wide screens
- FSR upscaling, and a choice of FXAA, MSAA, TAA or MetalFX
- Much shorter race loading: 27 seconds down to about 5 in our test
- Controller support and rumble
- An in-game settings page for graphics, resolution, frame rate and screen options

## How it works

1. **Recompile.** Python tools translate the game's 32-bit ARM functions into C, which is compiled for 64-bit ARM. The translated code is tested against the original
   running in the Unicorn CPU emulator.
2. **Run.** A C++ runtime gives that code the 32-bit memory, threads, files, audio and input it expects.
3. **Draw.** The game's OpenGL ES calls go through ANGLE to Metal. Shadows, lighting, water and upscaling are added on the way.
4. **Convert.** Separate tools turn content from the console and PC versions into the mobile game's format, in an add-on file kept outside the app.

## What's in this repository

| Folder | Contents |
| --- | --- |
| `tools/` | The ARM-to-C recompiler, its tests, and the content converters |
| `runtime/` | Memory, threads, graphics, lighting, effects and game fixes |
| `platform/` | The iOS app and a Mac test bench |
| `third_party/mfg/` | Third-party code under its own licence |

### Building
**It does not build from a fresh clone.** It needs game files from your own copies, plus lists extracted from them that are left out on purpose, and two of those have no script
here to recreate them ([details](analysis/README.md)). It's shared for reading and reference.

With those in place, you need a Mac with Xcode, CMake 3.20 or later, Python 3 (`capstone`, `pyelftools`, `unicorn`) and ANGLE (`tools/ios/build_angle.sh`).
`tools/ios/build_app.sh` has the steps.

The project used to be called SAART+, and much of the code still says so. Comments that mention `NOTES.md` or files in `analysis/` refer to private notes.

### Not included
- Online play: the original services are not used or revived
- The console version's battle arenas

## Legal

An unofficial, non-commercial fan project. It is not affiliated with or endorsed by SEGA or Sumo Digital. Sonic & All-Stars Racing Transformed, its logo, characters and
artwork belong to their owners; the logo and short clips appear here only to show what the project does. Please support the official releases.
