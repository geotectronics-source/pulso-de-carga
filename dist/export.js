/* Browser-local XLSX export. Bundled JSZip supplies the ZIP container. */
const excelNS = "http://schemas.openxmlformats.org/spreadsheetml/2006/main";
const relNS = "http://schemas.openxmlformats.org/package/2006/relationships";
const officeRel = "http://schemas.openxmlformats.org/officeDocument/2006/relationships";
function xmlText(value) {
  return String(value).replaceAll("&", "&amp;").replaceAll("<", "&lt;").replaceAll(">", "&gt;");
}
// Letra de la columna (A…Z, AA…): el libro puede pasar de 26 columnas con muchos modelos alternativos.
function columnName(j) {
  let s = "";
  for (let n = j + 1; n > 0; n = Math.floor((n - 1) / 26)) s = String.fromCharCode(65 + (n - 1) % 26) + s;
  return s;
}
// integers: columnas con números enteros (la «Hora AMM»), con formato 0 en vez de #,##0.00.
function worksheet(records, widths, integers = new Set()) {
  const cols = widths.map((width,i)=>`<col min="${i+1}" max="${i+1}" width="${width}" customWidth="1"/>`).join("");
  const rows = records.map((row,i)=>{
    const cells = row.map((value,j)=>{
      if (value == null) return "";
      const ref = columnName(j)+(i+1);
      if (typeof value === "number") return `<c r="${ref}" s="${integers.has(j)?3:2}"><v>${value}</v></c>`;
      return `<c r="${ref}" s="${i===0?1:0}" t="inlineStr"><is><t>${xmlText(value)}</t></is></c>`;
    }).join("");
    return `<row r="${i+1}">${cells}</row>`;
  }).join("");
  const end = columnName(widths.length-1)+records.length;
  return `<worksheet xmlns="${excelNS}"><sheetViews><sheetView workbookViewId="0"><pane ySplit="1" topLeftCell="A2" activePane="bottomLeft" state="frozen"/></sheetView></sheetViews><cols>${cols}</cols><sheetData>${rows}</sheetData><autoFilter ref="A1:${end}"/></worksheet>`;
}
function exportBook(day,cut,selectedIssue) {
  const z = new JSZip();
  const sheets = ["Proyección","Jornada"];
  const amm=day.source==="amm", proj=projection(day,cut), forecasts=proj.values;
  const k=issueCut(day,cut), event=selectedIssue||(k==null?null:availableIssues(day,k).at(-1));
  const issued=event?localLabel(event.issued):intervalStamp(day.date,cut);
  // La curva de hoy es la última emisión de su corte (cierre_horario._emision); si está pendiente, la última válida.
  const todayIssued=proj.issue?localLabel(proj.issue.issued):proj.cut==null?null:intervalStamp(day.date,proj.cut);
  const status=c=>c===cut?"Emisión del corte "+hour(cut):"Proyección pendiente en el corte "+hour(cut)+" · última emisión válida (corte "+hour(c)+")";
  // Con una emisión anterior elegida, hoy sigue en la última del corte (la del tablero y el reporte) y mañana usa la elegida.
  const todayNote=event&&proj.issue&&event.issued!==proj.issue.issued?" · hoy: última emisión del corte ("+localLabel(proj.issue.issued)+"); mañana: emisión elegida ("+localLabel(event.issued)+")":"";
  const closed=h=>day.cierres?.[h];
  // «Hora AMM» (1..24) junto al intervalo; los valores en curso o consolidados del AMM no entran al libro.
  const sheet=[["Emisión (GT)","Inicio objetivo (GT)","Fin objetivo (GT)","Hora AMM","Período","Programa (MW)","Proyección vigente (MW)","Preliminar (MW)","Ridge (MW)","Versión del programa","Recepción (GT)","Aviso anticipado","Estado de la proyección"]], at=[null];
  forecasts.forEach((value,offset)=>{
    const h=cut+offset, prog=day.program[h], c=closed(h), received=c?c.recepcion:day.plan_at;
    sheet.push([todayIssued,intervalStamp(day.date,h),intervalStamp(day.date,h+1),ammHour(h),"Hoy",prog,value,null,value,c?(c.archivo||"—")+" (al cierre)":day.today_version||"Original de apertura",received?localLabel(received):null,advanceNotices(null,value,prog).join(" / ")||null,status(proj.cut)+todayNote]);
    at.push(event?h-event.cut:null);
  });
  if(event){
    const {plan,pre,projection:active}=nextValues(day,event);
    for(let h=0;h<24;h++){
      sheet.push([issued,intervalStamp(day.next_date,h),intervalStamp(day.next_date,h+1),ammHour(h),"Mañana",plan?.program[h],active?.[h],pre?.[h],event.corrected?.[h],plan?.version,plan?localLabel(plan.received_at):null,advanceNotices(pre?.[h],event.corrected?.[h],plan?.program[h]).join(" / ")||null,status(event.cut)]);
      at.push(24-event.cut+h);
    }
  }
  const alternatives=Object.entries(event?.models||{});
  for(const [name,curve] of alternatives){
    sheet[0].push(name+" (MW)");
    for(let i=1;i<sheet.length;i++)sheet[i].push(at[i]!=null&&at[i]>=0?curve[at[i]]:null);
  }
  const label=amm?"DEM SNI · AMM":day.source==="synthetic"?"Sintéticos":day.simulated?"Reproducción":"Operativa";
  // Horas congeladas: programa al cierre y desvío del reporte; las demás, programa vigente (u original fuera del AMM).
  const log=[["Corte consultado (GT)","Objetivo (GT)","Fin objetivo (GT)","Hora AMM","Emisión a 1 h (GT)","Programa (MW)","Referencia del programa","Archivo del programa","Versión del archivo","Real conocido (MW)","Pronóstico a 1 h (MW)","Desvío (%)",amm?"Alerta >5 % (cierre)":"Aviso observado >5 %","Reporte y mensajes","Datos"]];
  // Lecturas de la pestaña; en una jornada archivada, la hoja Jornada suma todas las horas congeladas tras el último
  // guardado (p. ej. la Hora 24) aunque el corte elegido sea anterior: el libro se descarga desde un corte con emisión.
  const readings=knownReadings(day,cut,day.archived===true||day.connection==="archived",true);
  day.program.forEach((value,h)=>{
    const r=readings[h]??null, c=closed(h), d=deviation(r);
    const issuance=availableIssues(day,h).at(-1);
    const flag=!d?null:!amm?(d.alert?"Sí":"Sin aviso"):d.closed?(d.alert?"Alerta observada":"Sin alerta"):(d.alert?"Supera 5 % · sin cierre":"Sin cierre");
    log.push([intervalStamp(day.date,cut),intervalStamp(day.date,h),intervalStamp(day.date,h+1),ammHour(h),h<=cut?(issuance?localLabel(issuance.issued):amm?null:intervalStamp(day.date,h)):null,value,
      !amm?"Programa original":c?"Programa al cierre":"Programa vigente",c?c.archivo:day.today_version||null,c&&c.version!=null?"v"+c.version:null,
      r?.actual??null,h<=cut?day.forecasts[h]?.[0]:null,d?d.text.replace(" %",""):null,flag,c?closeState(c):null,label]);
  });
  z.file("xl/worksheets/sheet1.xml",worksheet(sheet,[22,22,22,11,10,16,24,18,14,28,22,30,44,...alternatives.map(()=>18)],new Set([3])));
  z.file("xl/worksheets/sheet2.xml",worksheet(log,[22,20,20,11,22,16,22,24,12,19,21,12,22,46,16],new Set([3])));
  z.file("xl/styles.xml",`<styleSheet xmlns="${excelNS}"><fonts count="2"><font><sz val="11"/><name val="Calibri"/></font><font><b/><sz val="11"/><color rgb="FFFFFFFF"/><name val="Calibri"/></font></fonts><fills count="3"><fill><patternFill patternType="none"/></fill><fill><patternFill patternType="gray125"/></fill><fill><patternFill patternType="solid"><fgColor rgb="FF17564B"/><bgColor indexed="64"/></patternFill></fill></fills><borders count="1"><border/></borders><cellStyleXfs count="1"><xf/></cellStyleXfs><cellXfs count="4"><xf xfId="0"/><xf xfId="0" fontId="1" fillId="2" applyFont="1" applyFill="1"/><xf xfId="0" numFmtId="4" applyNumberFormat="1"/><xf xfId="0" numFmtId="1" applyNumberFormat="1"/></cellXfs><cellStyles count="1"><cellStyle name="Normal" xfId="0" builtinId="0"/></cellStyles></styleSheet>`);
  z.file("xl/workbook.xml",`<workbook xmlns="${excelNS}" xmlns:r="${officeRel}"><sheets>${sheets.map((name,i)=>`<sheet name="${name}" sheetId="${i+1}" r:id="rId${i+1}"/>`).join("")}</sheets></workbook>`);
  const relationship=(i,type,target)=>`<Relationship Id="rId${i}" Type="${officeRel}/${type}" Target="${target}"/>`;
  z.file("_rels/.rels",`<Relationships xmlns="${relNS}">${relationship(1,"officeDocument","xl/workbook.xml")}</Relationships>`);
  z.file("xl/_rels/workbook.xml.rels",`<Relationships xmlns="${relNS}">${relationship(1,"worksheet","worksheets/sheet1.xml")}${relationship(2,"worksheet","worksheets/sheet2.xml")}${relationship(3,"styles","styles.xml")}</Relationships>`);
  const override=(name,type)=>`<Override PartName="/xl/${name}" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.${type}+xml"/>`;
  z.file("[Content_Types].xml",`<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Default Extension="xml" ContentType="application/xml"/>${override("workbook.xml","sheet.main")}${override("styles.xml","styles")}${override("worksheets/sheet1.xml","worksheet")}${override("worksheets/sheet2.xml","worksheet")}</Types>`);
  return z.generateAsync({type:"uint8array",compression:"DEFLATE"});
}
async function downloadForecast() {
  const day=data, selected=cut, proj=projection(day,selected);
  if (!proj.values.length) return;
  try {
    const edition=activeIssue(day,selected), k=issueCut(day,selected);
    const bytes=await exportBook(day,selected,edition);
    const url=URL.createObjectURL(new Blob([bytes],{type:"application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"}));
    const a=document.createElement("a");
    const shown=edition||proj.issue;
    const time=shown?shown.issued.slice(11,19).replaceAll(":",""):String(selected).padStart(2,"0")+"00";
    a.href=url;a.download=`Pulso_${day.date}_${time}_${edition?availableIssues(day,k).indexOf(edition)+1:0}.xlsx`;
    document.body.appendChild(a);a.click();a.remove();
    setTimeout(()=>URL.revokeObjectURL(url),30000);
  } catch {
    byId("status").textContent="No se pudo preparar el archivo Excel. Vuelve a intentar la descarga.";
  }
}
