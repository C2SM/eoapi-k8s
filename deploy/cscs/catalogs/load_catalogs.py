#!/usr/bin/env python3
"""Generate the SQL that loads catalogs.yaml into pgSTAC.

Reads the collection list (JSON array of {"id", "title"}) on stdin, assigns
every collection to a leaf catalog with the rules below, and writes one
transaction to stdout that:

  - upserts each catalog in catalogs.yaml as a `type: Catalog` row,
  - deletes Catalog rows that are no longer in catalogs.yaml,
  - sets `parent_ids` on every collection to its leaf catalog.

Fails without output if a collection matches no rule. The catalog tree with
collection counts goes to stderr. See README.md for the full pipeline.
"""

import json
import re
import sys
from pathlib import Path

import yaml

CMR_ID = re.compile(r"^C\d+-(?P<provider>[A-Z_]+)$")


def has(title, *words):
    """True if any of `words` occurs in `title` as a whole word, ignoring case."""
    return any(
        re.search(r"(?<![A-Za-z])" + re.escape(w) + r"(?![A-Za-z])", title, re.I)
        for w in words
    )


def first_match(title, rules):
    for leaf, words in rules:
        if has(title, *words):
            return leaf
    return None


# MODIS and VIIRS share product families; BRDF/Albedo is checked first because
# its titles also mention reflectance.
FAMILY_RULES = [
    ("land-surface-temperature", ["Land Surface Temperature", "Thermal Bands", "Emissivity"]),
    ("fire", ["Fire", "Active Fires", "Burned Area", "Thermal Anomalies"]),
    ("vegetation", ["Vegetation Indices", "Vegetation Index", "Leaf Area Index", "Phenology",
                    "Land Cover Dynamics", "Vegetation Continuous Fields"]),
    ("productivity-et", ["Gross Primary Productivity", "Net Primary Production",
                         "Gross and Net Primary Production", "Evapotranspiration",
                         "Net Photosynthesis", "Photosynthetically Active Radiation"]),
    ("surface-reflectance", ["Surface Reflectance", "Land Surface BRF", "Ocean Reflectance", "MAIAC"]),
    ("radiation-aerosol", ["Downward", "Surface Radiation", "Aerosol"]),
    ("land-cover-water", ["Land Cover", "Water Mask", "Water Reservoir"]),
    ("geolocation", ["Geolocation"]),
]


def modis_viirs_family(title):
    if has(title, "BRDF", "Albedo", "NBAR"):
        if has(title, "QA", "Quality", "Valid Observation", "Snow Status", "SnowStatus",
               "Uncertainty", "Local Solar Noon", "LocalSolarNoon"):
            return "brdf-albedo-quality"
        if has(title, "Parameter", "Parameter1", "Parameter2", "Parameter3", "Model Parameters"):
            return "brdf-albedo-model-parameters"
        if has(title, "NBAR", "Nadir BRDF-Adjusted"):
            return "brdf-albedo-nbar"
        return "brdf-albedo-albedo"
    return first_match(title, FAMILY_RULES)


# LP DAAC titles name the satellite "VIIRS/NPP", LAADS ones also "SNPP VIIRS",
# "VIIRS/NOAA20". NPP first, so that "VIIRS/NPP+JPSS1 ..." is filed with NPP.
VIIRS_SATELLITES = [
    ("npp", ["NPP", "SNPP"]),
    ("jpss1", ["JPSS1", "NOAA20", "NOAA-20"]),
    ("jpss2", ["JPSS2", "NOAA21", "NOAA-21"]),
]


def sensor_leaf(sensor, family, title):
    """`<sensor>-<family>`, and the satellite where the tree splits by it."""
    if family is None:
        return None
    if sensor == "viirs" and family in ("brdf-albedo-albedo", "brdf-albedo-model-parameters"):
        satellite = first_match(title, VIIRS_SATELLITES)
        return satellite and f"viirs-{family}-{satellite}"
    return f"{sensor}-{family}"


LP_OTHER_RULES = [
    ("ecostress", ["ECOSTRESS"]),
    ("emit", ["EMIT"]),
    ("gedi", ["GEDI"]),
    ("g-liht", ["G-LiHT"]),
    ("aster-camel", ["ASTER", "CAMEL"]),
    ("elevation", ["Shuttle Radar Topography", "NASADEM"]),
    ("hls-opera-dist", ["HLS", "OPERA"]),
    ("cropland", ["GFSAD", "Cropland", "Hyperspectral Imaging Spectral-library"]),
    ("landsat-derived", ["Web-Enabled Landsat", "Forest Cover Change", "Land Cover Mapping", "MuSLI"]),
    ("vegetation-climate-records", ["VIP", "Vegetation Continuous Fields"]),
    ("lpj-models", ["LPJ-EOSIM", "LPJ-PROSAIL"]),
    ("lst-climatologies", ["Earth Orbit Land Surface Temperature"]),
]

# Named campaigns before the generic GPM GV fallback, so that a
# "GPM GROUND VALIDATION ... IPHEx" title lands in IPHEx.
GHRC_RULES = [
    ("campaign-iphex", ["IPHEx"]),
    ("campaign-gcpex", ["GCPEX"]),
    ("campaign-olympex", ["OLYMPEX"]),
    ("campaign-mc3e", ["MC3E"]),
    ("campaign-ifloods", ["IFloodS"]),
    ("campaign-lpvex", ["LPVEx"]),
    ("campaign-hymex", ["HyMeX"]),
    ("campaign-impacts", ["IMPACTS"]),
    ("campaign-camex", ["CAMEX", "CAMEX-1", "CAMEX-2", "CAMEX-3", "CAMEX-4"]),
    ("campaign-cpex", ["CPEX", "CPEX-AW", "CPEX-CV"]),
    ("campaign-grip", ["GRIP"]),
    ("campaign-namma", ["NAMMA"]),
    ("campaign-tcsp", ["TCSP"]),
    ("campaign-hs3", ["HS3"]),
    ("campaign-tc4", ["TC4"]),
    ("campaign-epoch", ["EPOCH"]),
    ("campaign-lightning", ["GOES-R PLT", "ALOFT", "ACES", "RELAMPAGO"]),
    ("campaign-whymsie", ["WHyMSIE", "WH2yMSIE"]),
    ("campaign-other", ["CRYSTAL-FACE", "KWAJEX", "TRMM-LBA", "LBA", "TRMM Brazil", "TOGA",
                        "HOPEX", "FIRE III ACE", "CAPE EXPERIMENT", "JACKSONVILLE", "HIRAD"]),
    ("campaign-gpm-gv-other", ["GPM GROUND VALIDATION", "GPM GV", "SMAS"]),
    # SPoRT's Land Information System, not the Lightning Imaging Sensor.
    ("atmosphere-regional", ["Land Information System"]),
    ("lightning-glm", ["GLM"]),
    ("lightning-space", ["LIS", "OTD", "OLS"]),
    ("lightning-ground-networks", ["Lightning", "LMA", "LDAR", "WWLLN", "Field Mill", "Thunder"]),
    ("passive-microwave", ["SSM/I", "SSMIS", "AMSU", "TMI", "RSS", "SeaFlux", "Hail", "TCPF",
                           "AMSR", "MSU"]),
]

POCLOUD_RULES = [
    ("pre-swot-models", ["Pre-SWOT"]),
    ("swot", ["SWOT"]),
    ("ghrsst", ["GHRSST", "SST"]),
    ("smap-salinity", ["SMAP"]),
    ("opera-dswx", ["OPERA"]),
]

# LAADS (and LANCE's near-real-time MODIS): the AVHRR record, geostationary
# aerosol and Sentinel-3/Envisat apart; MODIS and VIIRS by product kind, the
# swath-level kinds first, then the land families above. Nighttime lights
# before the families: their titles say "BRDF-Adjusted".
LAADS_RULES = [
    ("avhrr-ltdr", ["AVHRR"]),
    ("geostationary-aerosol", ["ABI", "AHI", "GEO-LEO", "GEOLEO", "H08"]),
    ("ocean-color-olci-meris", ["OLCI", "SLSTR", "MERIS", "Full Resolution Full Swath",
                                "Reduced Resolution Geophysical"]),
]
SWATH_RULES = [
    ("nighttime-lights", ["Nighttime Lights", "Gridded Day Night Band"]),
    ("geolocation", ["Geolocation"]),
    ("radiances", ["Calibrated Radiances", "L1B"]),
    ("clouds-atmosphere", ["Cloud", "Clouds", "Cirrus", "Water Vapor", "Precipitable Water",
                           "Subsetting", "Fusion"]),
]


def laads_leaf(title):
    leaf = first_match(title, LAADS_RULES)
    if leaf:
        return leaf
    sensor = "modis" if has(title, "MODIS") else "viirs" if has(title, "VIIRS") else None
    if sensor is None:
        return None
    return sensor_leaf(sensor, first_match(title, SWATH_RULES) or modis_viirs_family(title), title)


# OB.DAAC is all ocean colour: by mission, the rest heritage.
OB_RULES = [
    ("ocean-color-pace", ["PACE"]),
    ("ocean-color-modis", ["MODIS"]),
    ("ocean-color-viirs", ["VIIRS"]),
    ("ocean-color-olci-meris", ["OLCI", "MERIS"]),
]

# ASDC's field campaigns by the campaign that starts the title, before the
# missions: a campaign title may name a satellite it flew under.
LARC_CAMPAIGNS = [
    ("campaign-gte", ("ABLE-", "CITE-", "PEM ", "TRACE-")),
    ("campaign-stratosphere", ("AASE ", "ASHOE", "STEP ", "SPADE ")),
    ("campaign-arcsix", ("ARCSIX",)),
    ("campaign-pace-pax", ("PACE-PAX",)),
    ("campaign-air-quality", ("ASIA-AQ", "STAQS", "Low Cost Sensors", "SARP")),
]
LARC_RULES = [
    ("calipso", ["CALIPSO", "CALIOP"]),
    ("ceres", ["CERES", "SatCORPS", "FLASHFlux"]),
    ("misr", ["MISR"]),
    ("dscovr", ["DSCOVR", "Deep Space Climate Observatory", "NISTAR", "EPIC"]),
    ("tempo", ["TEMPO"]),
]


def larc_leaf(title):
    if "PREFIRE" in title:
        return "prefire"
    # GloSSAC, the stratospheric aerosol climatology, rests on SAGE.
    if "SAGE III" in title or "Stratospheric Aerosol Climatology" in title:
        return "sage-iii"
    # A CERES title that is only its short name (CER_BDS_Terra-FM2_Edition4).
    if title.startswith("CER_"):
        return "ceres"
    for leaf, prefixes in LARC_CAMPAIGNS:
        if title.startswith(prefixes):
            return leaf
    return first_match(title, LARC_RULES)


# NSIDC: missions and campaigns first, then themes; snow and sea ice before
# passive microwave (snow water equivalent, ice concentration from SMMR and
# SSM/I), passive microwave before Nimbus (SMMR, ESMR).
NSIDC_RULES = [
    ("icesat", ["ICESat", "ATLAS", "GLAS", "CryoSat-2"]),
    ("icebridge-airborne", ["IceBridge", "LVIS"]),
    ("snowex", ["SnowEx", "ASO"]),
    ("smap-soil-moisture", ["SMAP", "SMAPVEX", "Aquarius", "CLASIC07", "PALS", "SMOS"]),
    ("high-mountain-asia", ["High Mountain Asia"]),
    ("snow-sea-ice", ["Snow", "Sea Ice", "Ice Concentration", "Ice Concentrations"]),
    ("ice-sheets-glaciers", ["Greenland", "Antarctica", "Antarctic", "Glacier", "Glaciers", "Glacial",
                             "Ice Sheet", "Ice Velocity", "ITS_LIVE", "Terminus"]),
    # After the ice sheets: a Greenland product also has an ice surface temperature.
    ("snow-sea-ice", ["Ice Surface Temperature", "State of Cryosphere"]),
    ("passive-microwave", ["AMSR", "AMSR-E", "AMSR2", "SSM/I", "SSMIS", "SMMR", "ESMR",
                           "Passive Microwave", "Brightness Temperature", "Brightness Temperatures",
                           "NSCAT", "SASS", "Radar Backscatter"]),
    ("nimbus-heritage", ["Nimbus"]),
]


def leaf_for(collection):
    """Leaf catalog id for a collection, or None if no rule matches."""
    cid = collection["id"]
    title = " ".join(collection["title"].split())
    if cid.startswith("dyamond-"):
        return "dyamond"
    if cid == "noaa-emergency-response":
        return "aerial-imagery"
    m = CMR_ID.match(cid)
    provider = m["provider"] if m else None
    if provider == "LPCLOUD":
        if title.startswith(("MODIS", "VIIRS")):
            return sensor_leaf(title[:5].lower(), modis_viirs_family(title), title)
        return first_match(title, LP_OTHER_RULES)
    if provider == "GHRC_DAAC":
        return first_match(title, GHRC_RULES) or "atmosphere-regional"
    if provider == "POCLOUD":
        return first_match(title, POCLOUD_RULES)
    if provider == "ASF":
        return "nisar" if title.startswith("NISAR") else "opera-sentinel-1"
    if provider == "LARC_CLOUD":
        return larc_leaf(title)
    if provider == "GES_DISC" and "NLDAS" in title:
        return "nldas"
    if provider == "NSIDC_CPRD":
        return first_match(title, NSIDC_RULES)
    if provider in ("LAADS", "LANCEMODIS"):
        return laads_leaf(title)
    if provider == "OB_CLOUD":
        return first_match(title, OB_RULES) or "ocean-color-heritage"
    if provider == "ORNL_CLOUD":
        return first_match(title, LP_OTHER_RULES)
    return None


def walk(nodes, parent=None):
    for node in nodes:
        yield node, parent
        yield from walk(node.get("children", []), node["id"])


def catalog_document(node, parent, count):
    links = []
    if preview := node.get("preview"):
        links.append({"rel": "preview", **preview})
    description = node["description"].strip()
    # Every catalog but the root, whose description says it at length. First,
    # so that the card's description, cut at 300 characters, keeps it.
    if parent:
        note = (
            "**1 collection**; whether you see it depends on your login."
            if count == 1
            else f"**{count:,} collections** in total; how many of them you see"
            " depends on your login."
        )
        description = f"{note}\n\n{description}"
    return {
        "type": "Catalog",
        "stac_version": "1.0.0",
        "id": node["id"],
        "title": node["title"],
        "description": description,
        "links": links,
        "parent_ids": [parent] if parent else [],
    }


def sql_literal(value):
    return "'" + value.replace("'", "''") + "'"


def main():
    tree = yaml.safe_load((Path(__file__).parent / "catalogs.yaml").read_text())
    nodes = list(walk(tree))
    ids = [n["id"] for n, _ in nodes]
    duplicates = {i for i in ids if ids.count(i) > 1}
    if duplicates:
        sys.exit(f"duplicate catalog ids: {sorted(duplicates)}")
    leaves = {n["id"] for n, _ in nodes if not n.get("children")}

    collections = json.load(sys.stdin)
    # Catalogs and collections share pgstac.collections: a catalog with a
    # collection's id would replace that collection.
    clashes = set(ids) & {c["id"] for c in collections}
    if clashes:
        sys.exit(f"catalog ids that are also collection ids: {sorted(clashes)}")
    membership, unmatched = {}, []
    for c in collections:
        leaf = leaf_for(c)
        if leaf in leaves:
            membership[c["id"]] = leaf
        else:
            unmatched.append(f"  {c['id']}: {c['title']} -> {leaf}")
    if unmatched:
        sys.exit("collections without a leaf catalog:\n" + "\n".join(unmatched))

    counts = {i: 0 for i in ids}
    parents = {n["id"]: p for n, p in nodes}
    for leaf in membership.values():
        node = leaf
        while node:
            counts[node] += 1
            node = parents[node]
    empty = [i for i in ids if counts[i] == 0]
    if empty:
        sys.exit(f"catalogs with no collections: {empty}")
    depth = {}
    for n, p in nodes:
        depth[n["id"]] = depth[p] + 1 if p else 0
        print(f"{'  ' * depth[n['id']]}{n['id']} ({counts[n['id']]})", file=sys.stderr)

    id_array = "ARRAY[" + ", ".join(sql_literal(i) for i in ids) + "]::text[]"
    out = [
        "-- Generated by deploy/cscs/catalogs/load_catalogs.py from catalogs.yaml.",
        "BEGIN;",
        # Same guard as above, against the live table rather than the input list.
        "DO $$ BEGIN IF EXISTS (SELECT 1 FROM pgstac.collections WHERE id = ANY ("
        + id_array
        + ") AND content->>'type' IS DISTINCT FROM 'Catalog') THEN"
        " RAISE EXCEPTION 'a catalog id is already used by a collection'; END IF; END $$;",
    ]
    for node, parent in nodes:
        doc = json.dumps(
            catalog_document(node, parent, counts[node["id"]]), ensure_ascii=False
        )
        if "$catalog$" in doc:
            sys.exit(f"{node['id']}: contains the SQL quote tag $catalog$")
        out.append(f"SELECT pgstac.upsert_collection($catalog${doc}$catalog$::jsonb);")
    out.append(
        f"DELETE FROM pgstac.collections WHERE content->>'type' = 'Catalog' AND id <> ALL ({id_array});"
    )
    values = ",\n  ".join(
        f"({sql_literal(cid)}, {sql_literal(json.dumps([leaf]))}::jsonb)"
        for cid, leaf in sorted(membership.items())
    )
    out.append(
        "UPDATE pgstac.collections c SET content = jsonb_set(c.content, '{parent_ids}', m.parent_ids)\n"
        f"FROM (VALUES\n  {values}\n) AS m(id, parent_ids)\n"
        "WHERE c.id = m.id AND c.content->>'type' = 'Collection';"
    )
    out.append("COMMIT;")
    print("\n".join(out))


if __name__ == "__main__":
    main()
