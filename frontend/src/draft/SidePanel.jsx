// Strategy standings and one bar per scored category.
//
// Both lists come from the snapshot and neither is counted here, which is why this
// file needed no change when the league went nine -> eleven -> nine: the bars render
// whatever `strengths` contains and the standings whatever builds survived the menu's
// category filter.
//
// The bars come from the panel described in section 9.4, which deliberately breaks the
// pricing layer's rules: your projected (imputed-filled) roster against ONE synthetic
// average opponent. Display only. It exists because an actual-picks-only panel reads
// ~0% in every counting category and ~100% in turnovers early on, which looks exactly
// like a sign bug and is not one.

// A bar within this of even money is drawn neutral, not good-or-bad.
//
// Not cosmetic caution -- a measured artifact. At pick 0 every team is the same imputed
// roster, so every bar is a true coin flip, and all but one come back as exactly
// 0.5. FT% comes back as 0.4999999999999981: the synthetic opponent is a WEIGHTED SUM of
// identical rows, which is not bitwise identical to the row itself, and a percentage
// category divides that residue by summed attempts. Painting that dust red tells the
// reader they are losing free throws when they are not. Same reasoning as
// `model/numerics.py::safe_zscore`, one layer up.
const EVEN = 1e-9

export default function SidePanel({ standings, strengths, locked, onLock, signals }) {
  return (
    <>
      <section className="panel">
        <h2>
          Build
          {locked.length > 0 && (
            <button className="link right" onClick={() => onLock([])}>unlock</button>
          )}
        </h2>
        <ul className="standings">
          {standings.map((build) => (
            <li key={build.name}>
              <button
                className="link grow left"
                title="Lock the blend to builds that concede these categories"
                onClick={() => onLock(build.punts)}
                disabled={build.punts.length === 0}
              >
                {build.name}
              </button>
              <div className="bar">
                <div className="fill" style={{ width: `${build.weight * 100}%` }} />
              </div>
              <span className="pct">{(build.weight * 100).toFixed(0)}%</span>
            </li>
          ))}
        </ul>
        <p className="note">
          Temperature {signals.temperature.toFixed(2)} — near-uniform early by design,
          sharpening as the board fills.
        </p>
      </section>

      <section className="panel">
        <h2>Category strengths</h2>
        <ul className="strengths">
          {strengths.map((bar) => (
            <li key={bar.category}>
              <span className="cat">{bar.label}</span>
              <div className="bar">
                <div
                  className={`fill ${barTone(bar.probability)}`}
                  style={{ width: `${bar.probability * 100}%` }}
                />
                <div className="midline" />
              </div>
              <span className="pct">{(bar.probability * 100).toFixed(0)}%</span>
            </li>
          ))}
        </ul>
        <p className="note">
          Projected roster vs one synthetic average opponent. Display only — this view
          never touches pricing.
        </p>
      </section>
    </>
  )
}

function barTone(probability) {
  if (Math.abs(probability - 0.5) <= EVEN) return ''
  return probability > 0.5 ? 'good' : 'bad'
}
