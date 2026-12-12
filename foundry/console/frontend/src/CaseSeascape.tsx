/** Decorative maritime illustration, independent of the case locations. */
function Boat() {
  return (
    <g stroke="#092437" strokeLinejoin="round">
      <path fill="#092133" d="M0 0L43 8 149 12 194 2 184 24 22 25Z" />
      <path fill="#e2ab67" stroke="none" d="M1 1L42 8 149 12 194 2 193 5 150 15 42 11 6 5Z" />
      <path fill="#153547" d="M97 10L97-18H156L161 9Z" />
      <path fill="#264756" d="M106-18L101-37H142L148-18Z" />
      <path fill="#ffc37a" d="M106-33H116V-22H109ZM119-33H127V-22H119ZM130-33H139L142-22H130Z" />
      <path fill="none" strokeWidth="3" d="M96-38H147M90-18H164M79 10V-70M71-60H91M66-48H96M131-38V-58" />
      <path fill="none" d="M3 2L79-67 182 5M38 9V-9H94M15 4V-4H38V7M52 9V-9M69 9V-9M158 9V-3H187V4M168-3V7M177-3V6M131-55L145-37" />
      <path stroke="none" fill="#f39b62" d="M78-69L59-67 68-63 78-64Z" />
      {[26, 42, 141, 173].map(x => <circle key={x} cx={x} cy={14} r="4" fill="#091b2c" stroke="#396071" strokeWidth="2" />)}
    </g>
  );
}

export default function CaseSeascape({ id }: { id: string }) {
  const sky = id === "ts-17" ? "#56d1b0" : id === "quang-nam-2023" ? "#91a9e5" : "#50c2d2";
  return (
    <svg className="cs-sea" viewBox="0 0 610 258" aria-hidden="true" preserveAspectRatio="xMaxYMid slice">
      <defs>
        <linearGradient id="sky" x2="0" y2="1">
          <stop stopColor="#102f49" /><stop offset=".62" stopColor={sky} />
          <stop offset="1" stopColor="#f7c281" />
        </linearGradient>
        <linearGradient id="sea" x2="0" y2="1">
          <stop stopColor={sky} /><stop offset=".38" stopColor="#226982" /><stop offset="1" stopColor="#0b2b44" />
        </linearGradient>
        <radialGradient id="light"><stop stopColor="#ffdc9e" /><stop offset="1" stopColor="#ffbe7d" stopOpacity="0" /></radialGradient>
        <linearGradient id="fade"><stop stopColor="#102437" /><stop offset="1" stopColor="#102437" stopOpacity="0" /></linearGradient>
      </defs>
      <path fill="url(#sky)" d="M0 0H610V149H0Z" />
      <circle cx="441" cy="116" r="119" fill="url(#light)" />
      <circle cx="441" cy="116" r="42" fill="#ffe6ad" />
      <g fill="#e9e4cc" opacity=".29">
        <path d="M235 57q33-4 42-2 21-8 53 0l33 2ZM433 85l63-4 44 4ZM298 113l66-4 95 4Z" />
        <path d="M445 37l23-1q16-4 24 0l42 1ZM485 116l44-3 44 3Z" />
      </g>
      <path fill="#396574" d="M0 139L85 95 172 138 247 125 260 121 275 124 303 111 335 127 348 125 416 150H0ZM477 145L508 136 532 113 547 119 570 100 584 106 610 89V150H469Z"/>
      <path fill="#153e50" d="M0 153V130L242 147 283 141 295 135 316 141 333 142 356 149ZM484 153L511 146 537 144 551 137 560 138 588 121 610 124V156Z"/>
      <path fill="url(#sea)" d="M0 148H610V258H0Z"/>
      {Array.from({length: 100}, (_, n) => (
        <path key={n} d={`M${(n*73)%612} ${149+(n*41)%108}h${8+n*23%70}`}
          stroke={n%3 ? "#a0dce2" : "#081d33"} opacity={n%3 ? .22 : .54} strokeWidth={n%4 === 0 ? 2 : 1} />
      ))}
      {Array.from({length: 32}, (_, n) => (
        <path key={n} d={`M${390+n*17%54} ${149+n*2.9}h${15+n*29%62}`}
          stroke="#ffdb93" opacity={.87-n/43} strokeWidth={n%3+1} />
      ))}
      <g fill="none" stroke="#133849" strokeWidth="1.6" strokeLinecap="round">
        <path d="M351 47q6-1 10 4 3-7 12-7M380 35q4 0 7 4 3-5 7-5M523 63q7 1 10 6 4-8 12-8M507 79q4 0 7 4 3-5 8-5"/>
      </g>
      <g transform="translate(217 166) scale(1.16)"><Boat /></g>
      <path fill="#0b2a40" d="M145 199L218 194 275 198 409 192 474 196 536 196 442 203 268 200 251 206Z" />
      {id === "scarborough-2024" ? (
        <g fill="#172b36" stroke="#182c39" strokeWidth="2">
          <path d="M487 221Q548 203 625 211" fill="none"/>
          {[490, 526, 555, 580, 602].map((x,i) => <ellipse key={x} cx={x} cy={219-5*i+i*i*.6} rx={7-i*.7} ry="5" fill="#eb9154" />)}
        </g>
      ) : <g transform="translate(486 155) scale(.4)"><Boat /></g>}
      <path fill="url(#fade)" d="M0 0H330V258H0Z" />
    </svg>
  );
}
