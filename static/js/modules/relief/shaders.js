/**
 * Ink for the relief block, as GLSL.
 *
 * The ground is drawn the way Tanaka Kitirō engraved it in 1950: contour lines
 * alone model the land, heavy where a slope matters to the light and hairline
 * where it does not. By day the heavy lines are the shaded slopes; the night
 * edition is a scratchboard, so the heavy lines are the lit ones.
 */

export const GROUND_VERTEX = `
precision highp float;
in vec3 position;
in vec2 uv;
in float level;
uniform mat4 uView;
uniform float uRise;
out vec2 vUv;
out vec3 vAt;
out float vLevel;
void main() {
  vUv = uv;
  vLevel = level;
  vAt = vec3(position.x, position.y * uRise, position.z);
  gl_Position = uView * vec4(vAt, 1.0);
}
`;

export const GROUND_FRAGMENT = `
precision highp float;
in vec2 vUv;
in vec3 vAt;
in float vLevel;
uniform sampler2D uSlopes;
uniform vec3 uPaper;
uniform vec3 uInk;
uniform vec3 uWater;
uniform vec3 uLight;
uniform float uNight;
uniform float uPixel;
uniform float uSurvey;
out vec4 color;

float lineAt(float level, float width) {
  float px = fwidth(level);
  float away = abs(fract(level + 0.5) - 0.5) / max(px, 1e-5);
  float half_ = width * uPixel * 0.5;
  float crowded = 1.0 - smoothstep(0.28, 0.62, px * uPixel);
  return (1.0 - smoothstep(half_ - 0.6, half_ + 0.6, away)) * crowded * min(width * uPixel, 1.0);
}

void main() {
  vec4 ground = texture(uSlopes, vUv);
  vec2 slope = ground.xy;
  float steep = length(slope);
  vec3 normal = normalize(vec3(-slope.x, 1.0, -slope.y));
  float lit = dot(normal, uLight);
  float flatLit = uLight.y;
  float facing = steep > 1e-4 ? dot(-slope / steep, normalize(uLight.xz)) : 0.0;

  // Heavy where the edition's light falls, or fails to.
  float weight = mix(-facing, facing, uNight);
  float body = smoothstep(0.02, 0.5, steep);
  float heavy = smoothstep(-0.45, 0.85, weight);

  vec3 stock = uPaper;
  float wash = clamp((mix(flatLit - lit, lit - flatLit, uNight)) * 1.15, -0.2, 0.75);
  stock = mix(stock, uInk, max(wash, 0.0) * mix(0.3, 0.3, uNight));
  stock = mix(stock, mix(vec3(1.0), vec3(0.0), uNight), max(-wash, 0.0) * 0.5);

  float survey = 1.0 - smoothstep(uSurvey, uSurvey + 0.6, vLevel);
  float fine = lineAt(vLevel, mix(0.55, 1.55, heavy * body));
  float index = lineAt(vLevel / 5.0, mix(0.8, 2.2, heavy * body));
  float ink = max(
    fine * mix(0.2, 0.8, heavy * body),
    index * mix(0.36, 0.95, heavy * body)
  );

  // Still water is ruled along the parallel, like the seas on an old chart.
  float water = smoothstep(0.35, 0.65, ground.z);
  float ruled = lineAt(vAt.z * 120.0, 0.9);
  vec3 printed = mix(stock, uInk, ink * survey * (1.0 - water));
  printed = mix(printed, mix(uPaper, uWater, 0.16 + ruled * 0.6), water * survey);
  color = vec4(printed, 1.0);
}
`;

export const WALL_VERTEX = `
precision highp float;
in vec3 position;
in float depth;
in vec3 normal;
uniform mat4 uView;
uniform float uRise;
uniform float uBase;
out float vDepth;
out vec3 vAt;
out vec3 vNormal;
void main() {
  float top = position.y * uRise;
  float y = mix(top, uBase, depth);
  vAt = vec3(position.x, y, position.z);
  vDepth = top - y;
  vNormal = normal;
  gl_Position = uView * vec4(vAt, 1.0);
}
`;

export const WALL_FRAGMENT = `
precision highp float;
in float vDepth;
in vec3 vAt;
in vec3 vNormal;
uniform vec3 uPaper;
uniform vec3 uInk;
uniform vec3 uLight;
uniform float uNight;
uniform float uPixel;
out vec4 color;

float ruled(float level, float width) {
  float px = fwidth(level);
  float away = abs(fract(level + 0.5) - 0.5) / max(px, 1e-5);
  float half_ = width * uPixel * 0.5;
  return (1.0 - smoothstep(half_ - 0.6, half_ + 0.6, away)) * (1.0 - smoothstep(0.3, 0.7, px * uPixel));
}

void main() {
  float lit = dot(vNormal, normalize(vec3(uLight.x, 0.0, uLight.z)));
  float shade = mix(0.5 - lit * 0.5, 0.5 + lit * 0.5, uNight);
  // Beds follow the ground above them and thin out with depth.
  float beds = ruled(pow(vDepth, 0.72) * 26.0, 0.8);
  float along = abs(vNormal.x) > 0.5 ? vAt.z : vAt.x;
  float hatch = ruled((along + vAt.y * 0.9) * 74.0, 0.75) * smoothstep(0.42, 0.75, shade);
  float ink = max(beds * mix(0.22, 0.62, shade), hatch * 0.42);
  vec3 stock = mix(uPaper, uInk, mix(0.045, 0.1, shade));
  color = vec4(mix(stock, uInk, ink), 1.0);
}
`;

/**
 * Streets as constant-width pen strokes. Each instance is one straight piece
 * from `a` to `b`; `stroke` carries when it was inked, its kind, its number,
 * and which ends stand on the base of the block (1 both, 2 only `b`).
 */
export const STROKE_VERTEX = `
precision highp float;
in vec2 corner;
in vec3 a;
in vec3 b;
in vec4 stroke;
uniform mat4 uView;
uniform vec2 uSize;
uniform float uRise;
uniform float uBase;
uniform float uPixel;
uniform float uPass;
uniform float uInked;
uniform float uFresh;
uniform float uHover;
uniform vec4 uWidths;
out float vSide;
out float vHalf;
flat out float vKind;
flat out float vAge;
flat out float vHover;

const float LIFT = 0.0035;

void main() {
  float inked = (stroke.y > 0.5 && stroke.y < 1.5 && stroke.x <= uInked) ? 1.0 : 0.0;
  float frame = stroke.y > 2.5 ? 1.0 : 0.0;
  bool drawn = uPass < 0.5 ? inked > 0.5 : (uPass < 1.5 ? inked < 0.5 : inked > 0.5);
  if (!drawn) {
    gl_Position = vec4(2.0, 2.0, 2.0, 1.0);
    return;
  }
  vHover = abs(stroke.z - uHover) < 0.5 ? 1.0 : 0.0;
  vKind = stroke.y;
  vAge = clamp((uInked - stroke.x) / max(uFresh, 1e-4), 0.0, 1.0);

  float lift = frame > 0.5 ? 0.0 : LIFT;
  float ya = stroke.w == 1.0 ? uBase : a.y * uRise + lift;
  float yb = stroke.w > 0.5 ? uBase : b.y * uRise + lift;
  vec4 ca = uView * vec4(a.x, ya, a.z, 1.0);
  vec4 cb = uView * vec4(b.x, yb, b.z, 1.0);
  vec2 sa = ca.xy / ca.w * uSize * 0.5;
  vec2 sb = cb.xy / cb.w * uSize * 0.5;
  vec2 along = sb - sa;
  along = length(along) > 1e-4 ? normalize(along) : vec2(1.0, 0.0);
  vec2 across = vec2(-along.y, along.x);

  float width = inked > 0.5 ? uWidths.x : (stroke.y > 1.5 ? uWidths.z : uWidths.y);
  width = frame > 0.5 ? uWidths.w : width;
  width += vHover * 2.2 + (1.0 - vAge) * inked * 1.8;
  if (uPass < 0.5) width += 2.6;
  float half_ = width * uPixel * 0.5;
  float reach = half_ + 0.75;

  vec4 at = corner.x < 0.5 ? ca : cb;
  vec2 offset = across * corner.y * reach + along * (corner.x * 2.0 - 1.0) * half_ * 0.6;
  at.xy += offset / uSize * 2.0 * at.w;
  // Streets print over the ground they lie on; the outline must not print
  // through it.
  at.z -= (frame > 0.5 ? 0.00004 : (uPass < 0.5 ? 0.0006 : 0.0009)) * at.w;
  vSide = corner.y * reach;
  vHalf = half_;
  gl_Position = at;
}
`;

export const STROKE_FRAGMENT = `
precision highp float;
in float vSide;
in float vHalf;
flat in float vKind;
flat in float vAge;
flat in float vHover;
uniform float uPass;
uniform vec3 uPaper;
uniform vec3 uInk;
uniform vec3 uDriven;
uniform vec3 uUndriven;
uniform vec3 uFreshInk;
out vec4 color;
void main() {
  float edge = 1.0 - smoothstep(vHalf - 0.75, vHalf + 0.75, abs(vSide));
  vec3 ink = uUndriven;
  float strength = 0.85;
  if (uPass < 0.5) {
    ink = uPaper;
    strength = 0.92;
  } else if (uPass > 1.5) {
    ink = mix(uFreshInk, uDriven, smoothstep(0.0, 1.0, vAge));
    strength = uPass > 2.5 ? 0.3 : 1.0;
  } else if (vKind > 1.5) {
    ink = uInk;
    strength = vKind > 2.5 ? 0.9 : 0.4;
  }
  if (uPass > 0.5) ink = mix(ink, uInk, vHover * 0.75);
  color = vec4(ink, edge * strength);
}
`;
