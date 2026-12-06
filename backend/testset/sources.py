"""Every external source of the test set, in one place (all public, no account needed).

* WorldView-3 raw scenes: IARPA Multi-View Stereo 3D Mapping Challenge (Buenos Aires) and
  CORE3D (UCSD), on the SpaceNet AWS bucket. Licence: see the SpaceNet / IARPA terms; used here
  for local testing only, not redistributed.
* Sentinel-2 L2A: Copernicus open data via the Element 84 Earth Search STAC (AWS).
* Copernicus DEM GLO-30 (AWS): terrain for the RPC ground truth.
* OpenAerialMap drone orthophotos (CC BY 4.0): ground texture for synthetic drone photos.
* OpenDroneMap example datasets with surveyed GCPs (sheffield_cross: DJI Phantom 3;
  helenenschacht: Autel EVO II Pro RTK, GCPs to 1-2 cm).
"""

from __future__ import annotations

from dataclasses import dataclass

SPACENET = "https://spacenet-dataset.s3.amazonaws.com/Hosted-Datasets"


@dataclass(frozen=True)
class Wv3Scene:
    id: str
    site: str
    terrain: str
    key: str  # S3 key without extension

    @property
    def ntf_url(self) -> str:
        return f"{SPACENET}/{self.key}.NTF"

    @property
    def tar_url(self) -> str:
        return f"{SPACENET}/{self.key}.tar"


# Chosen from all 120 scenes' .IMD files for a spread of off-nadir angle and season.
WV3_SCENES: tuple[Wv3Scene, ...] = (
    Wv3Scene("ba-2015-01-ona05", "buenos_aires", "flat",
             "MVS_dataset/WV3/PAN/11JAN15WV031000015JAN11135414-P1BS-500497283010_01_P001_________AAE_0AAAAABPABS0"),
    Wv3Scene("ba-2015-06-ona16", "buenos_aires", "flat",
             "MVS_dataset/WV3/PAN/18JUN15WV031000015JUN18140207-P1BS-500497285040_01_P001_________AAE_0AAAAABPABR0"),
    Wv3Scene("ba-2015-04-ona28", "buenos_aires", "flat",
             "MVS_dataset/WV3/PAN/02APR15WV031000015APR02134718-P1BS-500497282050_01_P001_________AAE_0AAAAABPABJ0"),
    Wv3Scene("ba-2015-12-ona43", "buenos_aires", "flat",
             "MVS_dataset/WV3/PAN/25DEC15WV031000015DEC25141705-P1BS-500526006020_01_P001_________AAE_0AAAAABPAAW0"),
    Wv3Scene("ucsd-2014-11-ona01", "san_diego", "hilly",
             "CORE3D-Public-Data/Satellite-Images/UCSD/WV3/PAN/09NOV14WV031300014NOV09182948-P1BS-500647758070_01_P001_________AAE_0AAAAABPABT0"),
    Wv3Scene("ucsd-2015-01-ona16", "san_diego", "hilly",
             "CORE3D-Public-Data/Satellite-Images/UCSD/WV3/PAN/24JAN15WV031300015JAN24183547-P1BS-500647760080_01_P001_________AAE_0AAAAABPABR0"),
    Wv3Scene("ucsd-2015-07-ona24", "san_diego", "hilly",
             "CORE3D-Public-Data/Satellite-Images/UCSD/WV3/PAN/27JUL15WV031300015JUL27185400-P1BS-500647759030_01_P001_________AAE_0AAAAABPABQ0"),
    Wv3Scene("ucsd-2014-12-ona24-msi", "san_diego", "hilly",
             "CORE3D-Public-Data/Satellite-Images/UCSD/WV3/MSI/14DEC23182236-M1BS-500647759010_01_P001"),
)  # fmt: skip


@dataclass(frozen=True)
class Site:
    id: str
    lon: float
    lat: float
    note: str


EARTH_SEARCH = "https://earth-search.aws.element84.com/v1/search"
S2_YEAR = "2023"
# Sentinel-2 sites: relief, snow, desert, tropics (clouds), high latitude, southern hemisphere.
S2_SITES: tuple[Site, ...] = (
    Site("alps", 7.749, 46.020, "Zermatt: high relief, snow in winter"),
    Site("kerala", 76.267, 9.966, "Kochi: tropical coast, monsoon clouds"),
    Site("dubai", 55.270, 25.200, "desert city"),
    Site("manaus", -60.020, -3.100, "Amazon: frequent cloud"),
    Site("iceland", -21.900, 64.130, "Reykjavik: high latitude"),
    Site("patagonia", -73.050, -50.940, "Torres del Paine: relief, southern hemisphere"),
)
S2_CROP_PX = 1024  # 10.24 km at 10 m


@dataclass(frozen=True)
class OrthoBase:
    id: str
    url: str
    note: str


# OpenAerialMap drone orthophotos (CC BY 4.0), large enough for oblique views.
OAM_BASES: tuple[OrthoBase, ...] = (
    OrthoBase("chattogram", "https://oin-hotosm-temp.s3.us-east-1.amazonaws.com/6a215ae7c01a692b78adbd4c/0/6a215ae7c01a692b78adbd4d.tif",
              "dense city, Bangladesh"),
    OrthoBase("lustica", "https://oin-hotosm-temp.s3.us-east-1.amazonaws.com/6a0f58888ec08a249378f516/0/6a0f58888ec08a249378f517.tif",
              "hilly coast, Montenegro"),
    OrthoBase("cape-maclear", "https://oin-hotosm-temp.s3.us-east-1.amazonaws.com/663666026049ef00013b8355/0/663666026049ef00013b8356.tif",
              "lakeside village, Malawi"),
    OrthoBase("budardalur", "https://oin-hotosm-temp.s3.us-east-1.amazonaws.com/6633b7da6049ef00013b8249/0/6633b7da6049ef00013b824a.tif",
              "small town, Iceland"),
)  # fmt: skip


@dataclass(frozen=True)
class DroneDataset:
    id: str
    raw_base: str  # raw.githubusercontent.com prefix
    gcp_file: str
    image_dir: str
    camera: str
    max_images: int = 10


DRONE_DATASETS: tuple[DroneDataset, ...] = (
    DroneDataset("sheffield_cross", "https://raw.githubusercontent.com/pierotofy/drone_dataset_sheffield_cross/master",
                 "gcp_file.txt", "", "DJI Phantom 3 (FC300S), oblique"),
    DroneDataset("helenenschacht", "https://raw.githubusercontent.com/OpenDroneMap/odm_data_helenenschacht/main",
                 "GCP/gcp_list.txt", "images/", "Autel EVO II Pro RTK, near-nadir"),
)  # fmt: skip
