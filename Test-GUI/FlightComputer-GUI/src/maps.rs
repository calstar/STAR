//! Offline map packs for the Map tab: one folder per area under
//! `Documents/STAR Flights/Maps/`, made before a trip by
//! `scripts/make_map_pack.py`:
//!
//! ```text
//! Maps/FAR/pack.json         name, bounds, centre, zooms, attribution
//! Maps/FAR/basemap.pmtiles   vector tiles (Protomaps, OpenStreetMap)
//! Maps/FAR/terrain.pmtiles   elevation, Terrarium PNG (optional)
//! ```
//!
//! The window reads the archives by byte range (PMTiles is made for that), so
//! nothing is served over the network and nothing is loaded whole. Only those
//! two file names inside a pack's own folder can be read.

use std::fs::File;
use std::io::{Read, Seek, SeekFrom};
use std::path::{Path, PathBuf};

use serde::{Deserialize, Serialize};

pub const BASEMAP: &str = "basemap.pmtiles";
pub const TERRAIN: &str = "terrain.pmtiles";
/// The most one read returns: a PMTiles directory or tile is far smaller.
pub const MAX_READ: u32 = 16 << 20;

/// What the window needs to show a pack.
#[derive(Serialize, Clone, Debug, PartialEq)]
pub struct MapPack {
    /// Its folder name: what `read` is given.
    pub id: String,
    pub name: String,
    /// West, south, east, north.
    pub bbox: [f64; 4],
    pub center: [f64; 2],
    pub basemap: bool,
    pub terrain: bool,
    pub basemap_maxzoom: u8,
    pub terrain_maxzoom: u8,
    pub attribution: Vec<String>,
}

#[derive(Deserialize)]
struct PackJson {
    name: Option<String>,
    bbox: [f64; 4],
    center: Option<[f64; 2]>,
    basemap: Option<Layer>,
    terrain: Option<Layer>,
    #[serde(default)]
    attribution: Vec<String>,
}

#[derive(Deserialize)]
struct Layer {
    maxzoom: Option<u8>,
}

/// `Maps` under the flights folder.
pub fn root(flights_root: &Path) -> PathBuf {
    flights_root.join("Maps")
}

/// Every folder under `root` with a readable pack.json and a basemap or a
/// terrain archive, by name.
pub fn list(root: &Path) -> Vec<MapPack> {
    let Ok(dir) = std::fs::read_dir(root) else { return Vec::new() };
    let mut out: Vec<MapPack> = dir
        .flatten()
        .filter_map(|e| {
            let id = e.file_name().to_string_lossy().into_owned();
            let path = e.path();
            if !path.is_dir() || id.starts_with('.') {
                return None;
            }
            let j: PackJson = serde_json::from_slice(&std::fs::read(path.join("pack.json")).ok()?).ok()?;
            let basemap = path.join(BASEMAP).is_file() && j.basemap.is_some();
            let terrain = path.join(TERRAIN).is_file() && j.terrain.is_some();
            if !basemap && !terrain {
                return None;
            }
            let [w, s, e, n] = j.bbox;
            Some(MapPack {
                name: j.name.unwrap_or_else(|| id.clone()),
                id,
                bbox: j.bbox,
                center: j.center.unwrap_or([(w + e) / 2.0, (s + n) / 2.0]),
                basemap,
                terrain,
                basemap_maxzoom: j.basemap.and_then(|l| l.maxzoom).unwrap_or(14),
                terrain_maxzoom: j.terrain.and_then(|l| l.maxzoom).unwrap_or(12),
                attribution: j.attribution,
            })
        })
        .collect();
    out.sort_by_key(|p| p.name.to_lowercase());
    out
}

/// `length` bytes at `offset` of a pack's basemap or terrain archive (fewer at
/// its end). Nothing outside `root/<pack>/{basemap,terrain}.pmtiles`.
pub fn read(root: &Path, pack: &str, file: &str, offset: u64, length: u32) -> Result<Vec<u8>, String> {
    let plain = !pack.is_empty() && !pack.starts_with('.') && !pack.contains(['/', '\\', ':']);
    if !plain || !(file == BASEMAP || file == TERRAIN) {
        return Err(format!("no map file {pack}/{file}"));
    }
    if length > MAX_READ {
        return Err(format!("read of {length} bytes refused (most {MAX_READ})"));
    }
    let path = root.join(pack).join(file);
    let mut f = File::open(&path).map_err(|e| format!("{}: {e}", path.display()))?;
    f.seek(SeekFrom::Start(offset)).map_err(|e| e.to_string())?;
    let mut buf = Vec::with_capacity(length as usize);
    f.take(length as u64).read_to_end(&mut buf).map_err(|e| e.to_string())?;
    Ok(buf)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn pack(root: &Path, id: &str, json: &str, files: &[&str]) {
        let d = root.join(id);
        std::fs::create_dir_all(&d).unwrap();
        std::fs::write(d.join("pack.json"), json).unwrap();
        for f in files {
            std::fs::write(d.join(f), (0u8..=255).collect::<Vec<_>>()).unwrap();
        }
    }

    #[test]
    fn packs_are_listed_by_name_with_what_they_hold() {
        let dir = tempfile::tempdir().unwrap();
        let r = dir.path();
        pack(
            r,
            "far",
            r#"{"name":"FAR","bbox":[-118,35,-117,36],"basemap":{"maxzoom":15},"terrain":{"maxzoom":12},"attribution":["OSM"]}"#,
            &[BASEMAP, TERRAIN],
        );
        pack(r, "base", r#"{"bbox":[0,0,2,2],"basemap":{}}"#, &[BASEMAP]);
        pack(r, "empty", r#"{"bbox":[0,0,1,1],"basemap":{}}"#, &[]); // no archive: left out
        pack(r, "broken", "{", &[BASEMAP]); // unreadable pack.json: left out
        let l = list(r);
        assert_eq!(l.iter().map(|p| p.id.as_str()).collect::<Vec<_>>(), ["base", "far"]);
        assert_eq!((l[0].name.as_str(), l[0].center, l[0].terrain, l[0].basemap_maxzoom), ("base", [1.0, 1.0], false, 14));
        assert_eq!((l[1].name.as_str(), l[1].terrain, l[1].basemap_maxzoom), ("FAR", true, 15));
        assert!(list(&r.join("missing")).is_empty());
    }

    #[test]
    fn reads_a_range_and_nothing_outside_a_pack() {
        let dir = tempfile::tempdir().unwrap();
        let r = dir.path();
        pack(r, "far", r#"{"bbox":[0,0,1,1],"basemap":{}}"#, &[BASEMAP]);
        std::fs::write(r.join("secret.txt"), "no").unwrap();
        assert_eq!(read(r, "far", BASEMAP, 10, 3).unwrap(), [10, 11, 12]);
        assert_eq!(read(r, "far", BASEMAP, 250, 100).unwrap().len(), 6, "short at the end");
        for (p, f) in [("..", "secret.txt"), ("far", "pack.json"), ("../far", BASEMAP), ("far/..", BASEMAP), ("", BASEMAP), (".", BASEMAP)]
        {
            assert!(read(r, p, f, 0, 4).is_err(), "{p}/{f}");
        }
        assert!(read(r, "far", BASEMAP, 0, MAX_READ + 1).is_err());
    }
}
