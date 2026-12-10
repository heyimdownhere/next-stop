// MapLibre 6 ships only as an ES module. map.js expects the `maplibregl` global it had
// with the old script build, so this sets it. map.js imports this module itself
// (loadLibs) when the map is first about to be seen.
import * as maplibregl from "./maplibre-gl.mjs";
window.maplibregl = maplibregl;
