/**
 * Agent avatars are Langflow's illustrated people, the same pictures users
 * pick for their own profile (served by /files/profile_pictures). A picture is
 * stored on the agent profile as "<folder>/<file>".
 */
import { BASE_URL_API } from "@/customization/config-constants";

const PEOPLE = (series: "01" | "02") =>
  Array.from(
    { length: 27 },
    (_, i) =>
      `People/People Avatar-${series}-${String(i + 1).padStart(2, "0")}.svg`,
  );

/** Every picture offered for agents, in picker order. */
export const AGENT_PICTURES: readonly string[] = [
  ...PEOPLE("01"),
  ...PEOPLE("02"),
];

const PICTURE_PATH = /^[A-Za-z0-9_-]+\/[A-Za-z0-9 _.-]+\.(svg|png|jpe?g|webp)$/;

function hash(seed: string): number {
  let value = 0;
  for (let i = 0; i < seed.length; i++)
    value = (value * 31 + seed.charCodeAt(i)) | 0;
  return Math.abs(value);
}

/** The picture an agent shows until someone picks one: stable per seed. */
export function seededPicture(seed: string): string {
  return AGENT_PICTURES[hash(seed) % AGENT_PICTURES.length];
}

/** The stored picture when it is a safe path, else the seeded default. */
export function resolvePicture(seed: string, picture?: string | null): string {
  return picture && PICTURE_PATH.test(picture) && !picture.includes("..")
    ? picture
    : seededPicture(seed);
}

export function pictureUrl(picture: string): string {
  return `${BASE_URL_API}files/profile_pictures/${picture
    .split("/")
    .map(encodeURIComponent)
    .join("/")}`;
}
