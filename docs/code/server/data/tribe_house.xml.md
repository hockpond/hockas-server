# server/data/tribe_house.xml

**What this file does.** It is the **default tribe house map**: the XML level a tribe gets in its private room (the *tribe house*) until the tribe chooses another map. Transformice maps are described in a small XML dialect (grounds, decorations, objects). The server does not interpret this XML at all: it reads the file, zlib-compresses it and sends it to the client inside the new-map packet, and the client builds the level. The file is one line, 509 bytes, with no trailing newline.

## Where it fits

| Direction | File | How |
|---|---|---|
| read by | `server/game/maps.py` | `DEFAULT_TRIBE_HOUSE_XML` path; `default_tribe_house()` (cached with `functools.lru_cache`) returns `CustomMap(code=0, xml, author='', category=TRIBE_HOUSE=22)`; `CustomMap.__post_init__` zlib-compresses it |
| used by | `server/game/room.py` | in `start_round`: if the room is a tribe house, the map code is `DEFAULT_TRIBE_HOUSE_MAP` (0) and no extracted map with code 0 exists in the database, this map is used |
| decided by | `server/game/room.py` (line 98) | a tribe's house map is `tribe.house_map`, or 0 when the tribe has none |
| tested by | `tests/test_tribes.py` | `test_tribe_house`: entering the house sends a new map with code 0, non-empty compressed XML and category 22 (`TRIBE_HOUSE`) |

```mermaid
flowchart LR
    xml[server/data/tribe_house.xml] -->|default_tribe_house, cached| maps[game/maps.py CustomMap code 0]
    maps -->|zlib-compressed XML| room[game/room.py start_round]
    room -->|new-map packet| client((Client draws the level))
```

## Key ideas

| Term | Meaning |
|---|---|
| Tribe | A player guild. Its members can enter a private room, the tribe house (room name prefix `*\x03`). |
| Map XML | Transformice's level format. Root `<C>`, settings `<P>`, and `<Z>` containing `<S>` (grounds), `<D>` (decorations, holes, cheese) and `<O>` (shaman objects). |
| Ground | A solid physical shape mice stand on (`<S>` inside `<S>`). |
| Decoration | A purely visual item (`<P>` inside `<D>`), such as furniture. |
| Hole | `<T>` inside `<D>`: where mice bring the cheese to finish the round. |
| zlib | The compression format (from Python's `zlib` module) the client expects for map XML. |

Attribute meanings below follow the community documentation of the map format; the server code never reads them, so they are not verified by anything in this repo.

## Walkthrough

### Line 1 — The whole file

```xml
<C><P /><Z><S><S Y="360" T="0" P="0,0,0.3,0.2,0,0,0,0" L="800" H="80" X="400" /></S><D><P Y="0" T="34" P="0,0" X="0" C="719b9f" /><T Y="320" X="49" /><P Y="320" T="16" X="224" P="0,0" /><P Y="319" T="17" X="311" P="0,0" /><P Y="284" T="18" P="1,0" X="337" C="57703e,e7c3d6" /><P Y="284" T="21" X="294" P="0,0" /><P Y="134" T="23" X="135" P="0,0" /><P Y="320" T="24" P="0,1" X="677" C="46788e" /><P Y="320" T="26" X="588" P="1,0" /><P Y="193" T="14" P="0,0" X="562" C="95311e,bde8f3,faf1b3" /></D><O /></Z></C>
```

The same content, pretty-printed for reading (the real file must stay as it is; whitespace changes are harmless to the client but there is no reason to change it):

```xml
<C>
  <P />
  <Z>
    <S>
      <S Y="360" T="0" P="0,0,0.3,0.2,0,0,0,0" L="800" H="80" X="400" />
    </S>
    <D>
      <P Y="0"   T="34" P="0,0" X="0"   C="719b9f" />
      <T Y="320" X="49" />
      <P Y="320" T="16" X="224" P="0,0" />
      <P Y="319" T="17" X="311" P="0,0" />
      <P Y="284" T="18" P="1,0" X="337" C="57703e,e7c3d6" />
      <P Y="284" T="21" X="294" P="0,0" />
      <P Y="134" T="23" X="135" P="0,0" />
      <P Y="320" T="24" P="0,1" X="677" C="46788e" />
      <P Y="320" T="26" X="588" P="1,0" />
      <P Y="193" T="14" P="0,0" X="562" C="95311e,bde8f3,faf1b3" />
    </D>
    <O />
  </Z>
</C>
```

| Element | What it is | Fields in this file |
|---|---|---|
| `<C>` | root of every map | — |
| `<P />` | map settings | empty: all defaults (normal size 800×400, normal gravity) |
| `<Z>` | container for the level content | — |
| `<S><S .../></S>` | list of grounds; one ground here | see below |
| `<D>...</D>` | decorations, plus the hole `<T>` | 9 decorations and 1 hole |
| `<O />` | shaman objects placed by the map | empty |

The single ground (the floor):

| Attribute | Value | Meaning |
|---|---|---|
| `T` | `0` | ground type 0 = wood |
| `X`, `Y` | `400`, `360` | centre point in pixels (y grows downward) |
| `L`, `H` | `800`, `80` | width and height: a floor across the whole 800-px map, top edge at y = 320 |
| `P` | `0,0,0.3,0.2,0,0,0,0` | physics: not dynamic, mass 0, friction 0.3, restitution (bounce) 0.2, angle 0, then rotation/damping flags all 0 |

The decorations (`<P>` inside `<D>`):

| Attribute | Meaning | Example |
|---|---|---|
| `T` | decoration type (which furniture picture) | `16`, `17`, `18`, ... |
| `X`, `Y` | position in pixels | most sit on the floor at y = 320 |
| `P` | two flags: first = drawn in the foreground (in front of mice), second = mirrored | `P="1,0"` foreground; `P="0,1"` mirrored |
| `C` | custom colours, comma-separated hex, one per colour slot | `C="95311e,bde8f3,faf1b3"` (3 slots) |

- `T="34"` at `0,0` with one colour is presumably a background-sized decoration.
- `<T Y="320" X="49" />` is the hole, near the left edge, on the floor.
- There is no `<F>` (cheese) and no spawn point, so mice use the default spawn; tribe houses have no time limit (`round_ends_at = math.inf`) and mice respawn after dying.

## How it behaves at runtime

1. A tribe member sends "enter tribe house" (`server/tribes/house.py`), and joins room `*\x03<tribe name>`.
2. The room's `start_round` picks map code 0 (no custom house map set), finds no database map with code 0, and calls `maps.default_tribe_house()`.
3. The first call reads this file, strips whitespace and builds a `CustomMap`, which compresses the XML once; later calls return the cached object.
4. The new-map packet carries code 0, the compressed XML, an empty author and category 22. The client draws the floor, furniture and hole.

## Gotchas

- Read once per server process (`lru_cache`): restart the server after editing.
- An extracted map stored in the database with code 0 would replace this default (`world.maps.get(0)` is checked first).
- The server does not validate the XML; a broken file only shows up as a broken map in the client.
- Do not add a byte-order mark or another encoding: the file is opened as UTF-8 and sent as is.
