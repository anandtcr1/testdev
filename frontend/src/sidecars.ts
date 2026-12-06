/**
 * Georeferencing files that belong to an image of the same name (same rules as the backend,
 * backend/app/ingest/sidecars.py): world files, .prj, .aux.xml, .RPB, _RPC.TXT, .IMD, .XML.
 * They are uploaded in one request with their image so the server can attach them.
 */

export const IMAGE_EXTENSIONS = [".tif", ".tiff", ".jp2", ".ntf", ".nitf", ".jpg", ".jpeg", ".png"];
const WORLD = [".wld", ".tfw", ".tifw", ".tiffw", ".jgw", ".jpgw", ".jpegw", ".pgw", ".pngw", ".j2w", ".jp2w", ".ntw", ".ntfw"];
const OTHER = [".prj", ".rpb", ".imd", ".xml"];
export const SIDECAR_ACCEPT = [...WORLD, ...OTHER, ".txt"];

const ext = (name: string) => {
  const i = name.lastIndexOf(".");
  return i < 0 ? "" : name.slice(i).toLowerCase();
};
const stem = (name: string) => {
  const i = name.lastIndexOf(".");
  return (i < 0 ? name : name.slice(0, i)).toLowerCase();
};

export function isImage(name: string): boolean {
  return IMAGE_EXTENSIONS.includes(ext(name));
}

/** Whether `other` is a sidecar file of the image `image`. */
export function isSidecarOf(image: string, other: string): boolean {
  const full = image.toLowerCase();
  const base = stem(image);
  const name = other.toLowerCase();
  if (name === full) return false;
  if (name === `${full}.aux.xml` || name === `${base}.aux.xml` || name === `${base}_rpc.txt`) return true;
  return stem(name) === base && (WORLD.includes(ext(name)) || OTHER.includes(ext(name)));
}

export interface UploadGroup {
  image: File;
  sidecars: File[];
}

/** Images with their sidecar files, plus files that belong to no image in the selection. */
export function groupUploads(files: File[]): { groups: UploadGroup[]; orphans: File[] } {
  const images = files.filter((f) => isImage(f.name));
  const rest = files.filter((f) => !isImage(f.name));
  const claimed = new Set<File>();
  const groups = images.map((image) => {
    const sidecars = rest.filter((f) => !claimed.has(f) && isSidecarOf(image.name, f.name));
    sidecars.forEach((f) => claimed.add(f));
    return { image, sidecars };
  });
  return { groups, orphans: rest.filter((f) => !claimed.has(f)) };
}
