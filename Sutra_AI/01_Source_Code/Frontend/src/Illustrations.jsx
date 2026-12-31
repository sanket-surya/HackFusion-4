export function CityIllustration() {
  return <svg className="city-art" viewBox="0 0 560 330" aria-hidden="true" xmlns="http://www.w3.org/2000/svg">
    <defs>
      <pattern id="dots" width="9" height="9" patternUnits="userSpaceOnUse"><circle cx="2" cy="2" r="1" fill="#b7a4bf"/></pattern>
    </defs>
    <path d="M28 266C70 231 70 130 152 90S330 32 422 75s119 123 107 192Z" fill="#e8dfea"/>
    <circle cx="412" cy="62" r="27" fill="#d5b881"/>
    <path d="M32 267h496l-43 37H80Z" fill="#c9b9ce"/>
    <path d="M32 267h496l-18 12H51Z" fill="#a892af"/>
    <g stroke="#745981" strokeWidth="1.5" strokeLinejoin="round">
      <path d="M81 171l51-25 64 25-52 26Z" fill="#cbb8d1"/>
      <path d="M81 171v87l63 17v-78Z" fill="#e8dbe9"/><path d="M144 197l52-26v81l-52 23Z" fill="#b49abc"/>
      <path d="M185 111l55-27 71 29-58 30Z" fill="#ceb9d4"/>
      <path d="M185 111v139l68 22V143Z" fill="#f4e8db"/><path d="M253 143l58-30v133l-58 26Z" fill="#ad92b7"/>
      <path d="M201 101V90l36-17 42 16v12l-39-17Z" fill="#f4e8db"/>
      <path d="M310 156l48-24 65 24-50 26Z" fill="#d6c3d9"/>
      <path d="M310 156v95l63 21v-90Z" fill="#e6d9e5"/><path d="M373 182l50-26v91l-50 25Z" fill="#b49abc"/>
      <path d="M411 190l36-17 47 18-38 19Z" fill="#d6c3d9"/><path d="M411 190v64l45 15v-59Z" fill="#f2e3d6"/><path d="M456 210l38-19v62l-38 16Z" fill="#b49abc"/>
    </g>
    <g fill="#84698e">
      {[0,1,2].map(row=>[0,1,2].map(col=><path key={row+'-'+col} d={`M${198+col*16} ${129+row*27+col*5}l10 3v15l-10-3Z`}/>))}
      {[0,1,2].map(row=>[0,1].map(col=><path key={row+'-'+col} d={`M${263+col*20} ${151+row*27-col*10}l12-6v15l-12 6Z`}/>))}
      {[0,1].map(row=>[0,1,2].map(col=><path key={row+'-'+col} d={`M${321+col*15} ${175+row*25+col*5}l9 3v13l-9-3Z`}/>))}
      {[0,1].map(col=><path key={col} d={`M${92+col*20} ${189+col*6}l12 4v16l-12-4Z`}/>)}
      <path d="M215 224l20 6v32l-20-6Z"/><path d="M157 219l14-7v36l-14 7Z"/>
    </g>
    <g stroke="#765681" strokeWidth="2" fill="none"><path d="M53 264v-31m-10 5 10-10 10 10"/><path d="M393 276v-28"/><path d="M508 261v-25"/></g>
    <g fill="#a38aab" stroke="#765681" strokeWidth="1.5"><ellipse cx="53" cy="222" rx="13" ry="19"/><ellipse cx="393" cy="241" rx="11" ry="15"/><ellipse cx="508" cy="229" rx="10" ry="15"/></g>
    <g transform="translate(343 45) rotate(9)">
      <rect x="6" y="8" width="72" height="91" rx="7" fill="#b39cbc"/>
      <rect width="72" height="91" rx="7" fill="#fcf7ef" stroke="#765681" strokeWidth="1.5"/>
      <path d="M14 22h38M14 32h44M14 42h29" stroke="#b29bbb" strokeWidth="3" strokeLinecap="round"/>
      <circle cx="48" cy="68" r="15" fill="#704b80"/><path d="m41 68 5 5 10-11" fill="none" stroke="#fff" strokeWidth="2.6" strokeLinecap="round" strokeLinejoin="round"/>
    </g>
    <path d="M88 289h110m24 0h68m24 0h100" stroke="#f4e8dc" strokeWidth="3" strokeLinecap="round"/>
    <path d="M111 112h44v25h-44Z" fill="url(#dots)" opacity=".65"/>
  </svg>
}
export function AreaMap({ selected, onSelect, counts, labels }) {
  const areas = [
    { d:'M18 18L158 15 170 86 103 116 22 91Z', x:78,y:59 },
    { d:'M165 15L302 23 327 99 244 119 176 87Z', x:234,y:59 },
    { d:'M23 99L103 123 173 96 203 183 136 206 20 178Z', x:94,y:160 },
    { d:'M181 96L245 127 330 107 340 190 208 185Z', x:270,y:155 },
  ]
  return <svg className="area-map" viewBox="0 0 360 225" role="img" aria-label={labels.map((l,i)=>l+' '+counts[i]).join(', ')}>
    <rect width="360" height="225" rx="10" fill="#f3f0e9"/>
    <g fill="none" stroke="#d9d0c6" strokeWidth="3"><path d="M0 106L103 120 176 91 244 123 360 102"/><path d="M163 0l11 90 31 100 17 35"/><path d="M0 191l135 20 73-22 152 14"/></g>
    {areas.map((a,i)=><g key={i} role="button" tabIndex="0" aria-label={labels[i]+' '+counts[i]} onClick={()=>onSelect(i)} onKeyDown={e=>{if(e.key==='Enter'||e.key===' '){e.preventDefault();onSelect(i)}}} style={{cursor:'pointer'}}>
      <path d={a.d} fill={selected===i?'#79528a':['#d6c6db','#c3adcd','#e3d7e4','#d0bed5'][i]} stroke="#fff" strokeWidth="2"/>
      <text x={a.x} y={a.y} textAnchor="middle" fill="#41264d" fontSize="13" fontWeight="600">{counts[i]}</text>
    </g>)}
  </svg>
}
export function RepairIllustration({ after }) {
  return <svg viewBox="0 0 320 155" className="repair-art" aria-hidden="true">
    <rect width="320" height="155" fill="#e8e0d6"/>
    <path d="M0 58l320-14v111H0Z" fill="#aaa2a9"/>
    <path d="M0 58l320-14v14L0 74Z" fill="#cbb9a6"/>
    <path d="M0 129l320-22" stroke="#f3e8d3" strokeWidth="4" strokeDasharray="26 17"/>
    {after ? <path d="M93 85l70-9 48 17-67 12Z" fill="#827983" stroke="#756b76"/> :
      <g><path d="M90 88l25-12 35 3 17-6 44 19-33 13-47 3Z" fill="#665866"/>
      <path d="M104 88l28-4 30 5 23-1 12 5-32 8-34 2Z" fill="#514454"/>
      <path d="M91 90l-9 8 20 3m69-27 10-7 15 5" stroke="#756b76" fill="none"/></g>}
    <path d="M15 44V20h35v25m10 0V12h44v33m12-1V25h35v18" fill="#c5b3c7" stroke="#ab99b0"/>
  </svg>
}
