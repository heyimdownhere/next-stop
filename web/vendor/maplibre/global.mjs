// MapLibre 6 ships only as an ES module. map.js expects the `maplibregl` global it had
// with the old script build, so this sets it. map.js imports this module itself once
// the board is up (its address is in index.html's #maplibre-src template).
import * as maplibregl from "./maplibre-gl.mjs";
window.maplibregl = maplibregl;
