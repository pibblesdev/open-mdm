import { useEffect, useRef, useState } from "react";

const HEIGHT = 260, LEFT = 48, RIGHT = 12, TOP = 12, BOTTOM = 28;

export function timeOf(i: number, minutes: number) {
  const m = i * minutes;
  return `${String(Math.floor(m / 60)).padStart(2, "0")}:${String(m % 60).padStart(2, "0")}`;
}

function niceStep(range: number) {
  const raw = range / 4, power = 10 ** Math.floor(Math.log10(raw));
  return [1, 2, 2.5, 5, 10].map((m) => m * power).find((s) => s >= raw)!;
}

type Props = { values: (number | null)[]; typical: number[] | null; held: boolean[]; minutes: number; unit: string };

export function Chart({ values, typical, held, minutes, unit }: Props) {
  const box = useRef<HTMLDivElement>(null);
  const [width, setWidth] = useState(720);
  const [hover, setHover] = useState<number | null>(null);
  useEffect(() => {
    const observer = new ResizeObserver(([entry]) => setWidth(Math.max(280, entry.contentRect.width)));
    observer.observe(box.current!);
    return () => observer.disconnect();
  }, []);

  const all = [0, ...values.map((v) => v ?? 0), ...(typical ?? [])];
  const step = niceStep(Math.max(...all) - Math.min(...all) || 1);
  const low = Math.floor(Math.min(...all) / step) * step, high = Math.max(Math.ceil(Math.max(...all) / step), 1) * step;
  const y = (v: number) => TOP + ((high - v) / (high - low)) * (HEIGHT - TOP - BOTTOM);
  const slot = (width - LEFT - RIGHT) / values.length;
  const bar = Math.max(1, Math.min(24, slot - 2));
  const middle = (i: number) => LEFT + slot * (i + 0.5);
  const ticks = Array.from({ length: Math.round((high - low) / step) + 1 }, (_, i) => low + i * step);
  const perHour = 60 / minutes, everyHours = width < 480 ? 6 : 3;

  function shape(i: number, v: number) {
    const x = middle(i) - bar / 2, base = y(0), end = y(v), r = Math.min(4, bar / 2, Math.abs(base - end)), s = v < 0 ? -1 : 1;
    return `M${x},${base}V${end + s * r}Q${x},${end} ${x + r},${end}H${x + bar - r}Q${x + bar},${end} ${x + bar},${end + s * r}V${base}Z`;
  }

  return (
    <figure className="chart" ref={box}>
      <figcaption className="legend">
        <span><i className="swatch read" />Read</span>
        <span><i className="swatch held" />Needs your decision</span>
        {typical && <span><i className="key typical" />Typical for this weekday</span>}
      </figcaption>
      <svg width={width} height={HEIGHT} role="img" aria-label={`${unit} per interval. The table below has every value.`}
           onPointerLeave={() => setHover(null)}>
        {ticks.map((t) => (
          <g key={t}>
            <line x1={LEFT} x2={width - RIGHT} y1={y(t)} y2={y(t)} className={Math.abs(t) < step / 1000 ? "axis" : "grid"} />
            <text x={LEFT - 8} y={y(t)} dy="0.32em" textAnchor="end">{Number(t.toFixed(3))}</text>
          </g>
        ))}
        {values.map((_, i) => i % (perHour * everyHours) === 0 && (
          <text key={i} x={middle(i)} y={HEIGHT - 8} textAnchor="middle">{timeOf(i, minutes)}</text>
        ))}
        {held.map((h, i) => h && <rect key={i} x={LEFT + slot * i} y={TOP} width={slot} height={HEIGHT - TOP - BOTTOM} className="held-band" />)}
        {values.map((v, i) => v !== null && v !== 0 && (
          <path key={i} d={shape(i, v)} className={`${held[i] ? "held" : "read"} ${hover === i ? "lift" : ""}`} />
        ))}
        {typical && <polyline className="typical" points={typical.map((v, i) => `${middle(i)},${y(v)}`).join(" ")} />}
        {values.map((_, i) => (
          <rect key={i} x={LEFT + slot * i} y={TOP} width={slot} height={HEIGHT - TOP - BOTTOM} fill="transparent"
                onPointerMove={() => setHover(i)} />
        ))}
      </svg>
      {hover !== null && hover < values.length && (
        <div className="tooltip" style={{ left: Math.min(Math.max(middle(hover), 80), width - 80) }}>
          <div>{timeOf(hover, minutes)} to {timeOf(hover + 1, minutes)}</div>
          <div><i className={`key ${held[hover] ? "held" : "read"}`} /><b>{values[hover] ?? "None"}</b> read</div>
          {typical && <div><i className="key typical" /><b>{typical[hover]}</b> typical</div>}
        </div>
      )}
    </figure>
  );
}
