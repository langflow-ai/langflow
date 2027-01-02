/** The Assistant's colors, as in the design tokens. */
const TOKENS = [
  "--accent-assistant-purple",
  "--accent-assistant-brand",
  "--accent-indigo-foreground",
  "--accent-assistant-brand",
  "--accent-assistant-purple",
];
/** For a theme without these tokens: an invalid color would throw while painting. */
const FALLBACK = "270 100% 73%";
const TURN = Math.PI * 2;

export type OrbMotion = {
  /** 0 is asleep and 1 is awake. */
  energy: number;
  /** 0 while the petals are closed, 1 when the assistant is ready to listen. */
  open: number;
  /** Loudness of the conversation, from 0 to 1. */
  level: number;
  /** Seconds that pass faster while the assistant thinks. */
  time: number;
};

export function readOrbColors(element: Element): string[] {
  const style = getComputedStyle(element);
  return TOKENS.map(
    (token) => style.getPropertyValue(token).trim() || FALLBACK,
  );
}

const hsl = (color: string, alpha: number) => `hsl(${color} / ${alpha})`;

/** One petal: a closed curve from the center that swells with the voice. */
function paintPetal(
  context: CanvasRenderingContext2D,
  length: number,
  width: number,
): void {
  context.beginPath();
  context.moveTo(0, 0);
  context.bezierCurveTo(width, -length * 0.25, width, -length, 0, -length);
  context.bezierCurveTo(-width * 0.8, -length, -width, -length * 0.2, 0, 0);
  context.fill();
}

function paintFlower(
  context: CanvasRenderingContext2D,
  radius: number,
  colors: string[],
  { energy, open, level, time }: OrbMotion,
): void {
  const spin = time * (0.5 + (1 - open) * energy * 2);
  colors.forEach((color, index) => {
    const breath = 0.5 + 0.5 * Math.sin(time * 1.7 + index * 1.9);
    const length =
      radius *
      Math.min(0.94, 0.24 + open * (0.42 + 0.1 * breath + 0.2 * level));
    const width = radius * (0.14 + open * (0.32 + 0.1 * breath + 0.1 * level));
    context.save();
    // Even spacing with a small sway keeps the flower whole at any moment.
    context.rotate(
      spin +
        (index * TURN) / colors.length +
        0.25 * Math.sin(time * 0.9 + index * 2.1),
    );
    const fill = context.createLinearGradient(0, 0, 0, -length);
    fill.addColorStop(0, hsl(color, 0.12 + energy * 0.2));
    fill.addColorStop(1, hsl(color, 0.45 + energy * 0.35));
    context.fillStyle = fill;
    paintPetal(context, length, width);
    context.restore();
  });

  const glow = radius * (0.14 + open * (0.22 + level * 0.3));
  const core = context.createRadialGradient(0, 0, 0, 0, 0, glow);
  core.addColorStop(0, `hsl(0 0% 100% / ${open * (0.3 + energy * 0.7)})`);
  core.addColorStop(0.45, `hsl(320 100% 88% / ${open * energy * 0.65})`);
  core.addColorStop(1, "hsl(320 100% 80% / 0)");
  context.fillStyle = core;
  context.fillRect(-radius, -radius, radius * 2, radius * 2);
}

/** The light that circles the glass until the assistant is ready. */
function paintWaiting(
  context: CanvasRenderingContext2D,
  radius: number,
  colors: string[],
  { energy, open, time }: OrbMotion,
): void {
  const strength = energy * (1 - open);
  if (strength < 0.02) return;
  const trail = context.createConicGradient(time * 5, 0, 0);
  trail.addColorStop(0, hsl(colors[1], 0));
  trail.addColorStop(0.45, hsl(colors[0], 0));
  trail.addColorStop(1, hsl(colors[1], strength));
  context.strokeStyle = trail;
  context.lineWidth = 3;
  context.beginPath();
  context.arc(0, 0, radius - 2, 0, TURN);
  context.stroke();
}

/** Paints the glass sphere: dark body, the flower, and the light on the glass. */
export function paintOrb(
  context: CanvasRenderingContext2D,
  size: number,
  colors: string[],
  motion: OrbMotion,
): void {
  const radius = size / 2;
  context.clearRect(0, 0, size, size);
  context.save();
  context.translate(radius, radius);
  context.beginPath();
  context.arc(0, 0, radius, 0, TURN);
  context.clip();

  const body = context.createRadialGradient(0, -radius * 0.3, 0, 0, 0, radius);
  body.addColorStop(0, "hsl(265 45% 22%)");
  body.addColorStop(0.7, "hsl(280 55% 11%)");
  body.addColorStop(1, "hsl(300 50% 20%)");
  context.fillStyle = body;
  context.fillRect(-radius, -radius, size, size);

  context.globalCompositeOperation = "lighter";
  paintFlower(context, radius, colors, motion);
  paintWaiting(context, radius, colors, motion);

  const shine = context.createLinearGradient(0, -radius, 0, -radius * 0.3);
  shine.addColorStop(0, "hsl(0 0% 100% / 0.16)");
  shine.addColorStop(1, "hsl(0 0% 100% / 0)");
  context.fillStyle = shine;
  context.beginPath();
  context.ellipse(0, -radius * 0.58, radius * 0.6, radius * 0.32, 0, 0, TURN);
  context.fill();
  context.restore();
}
