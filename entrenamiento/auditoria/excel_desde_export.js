// Genera el Excel del tablero con el export.js real (más next.js, los ayudantes de app.js y JSZip)
// sobre un payload de /api/pronostico/{día}, igual que el botón «Descargar Excel» en modo en vivo:
// corte = horas leídas (el tablero sigue el corte actual) y la última emisión del corte.
// Uso: node excel_desde_export.js <carpeta_js> <payload.json> <salida.xlsx>
// <carpeta_js> contiene app.js, next.js, export.js y vendor/jszip.min.js (dist/ o lo servido).
// Imprime en stdout un JSON {cut, edicion, bytes}. Sin red, sin DOM: solo un document mínimo.
"use strict";
const fs=require("fs"),vm=require("vm"),path=require("path");
const [dir,payloadPath,out]=process.argv.slice(2);
if(!dir||!payloadPath||!out){console.error("uso: node excel_desde_export.js <carpeta_js> <payload.json> <salida.xlsx>");process.exit(2);}
globalThis.window=globalThis;globalThis.self=globalThis;
// edition.value="-1": activeIssue cae en list.at(-1), la opción que renderNext deja elegida por omisión.
globalThis.document={getElementById:()=>({value:"-1"})};
const leer=f=>fs.readFileSync(path.join(dir,f),"utf8");
// Ayudantes de una línea de app.js (hour, fmt, signed, pct, exceeded…): solo definiciones flecha,
// sin ejecutar el resto del archivo (que usa el DOM).
for(const line of leer("app.js").split(/\r?\n/)){
  if(!/^const\s+\w+\s*=\s*(\([^)]*\)|\w+)\s*=>.*;\s*$/.test(line))continue;
  try{vm.runInThisContext(line.replace(/^const\s+/,"var "),{filename:"app.js"});}catch{/* nombre repetido: se omite */}
}
for(const f of ["vendor/jszip.min.js","next.js","export.js"])vm.runInThisContext(leer(f),{filename:f});
(async()=>{
  const day=JSON.parse(fs.readFileSync(payloadPath,"utf8"));
  const cut=day.readings.length;
  const k=typeof issueCut==="function"?issueCut(day,cut):cut;
  const ev=k==null?undefined:availableIssues(day,k).at(-1);
  const bytes=await exportBook(day,cut,ev);
  fs.writeFileSync(out,Buffer.from(bytes));
  process.stdout.write(JSON.stringify({cut,edicion:ev?ev.issued:null,bytes:bytes.length}));
})().catch(e=>{console.error(String(e&&e.stack||e).slice(0,800));process.exit(1);});
