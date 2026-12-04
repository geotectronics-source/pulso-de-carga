/* Browser-local XLSX export. Bundled JSZip supplies the ZIP container. */
const excelNS = "http://schemas.openxmlformats.org/spreadsheetml/2006/main";
const relNS = "http://schemas.openxmlformats.org/package/2006/relationships";
const officeRel = "http://schemas.openxmlformats.org/officeDocument/2006/relationships";
function xmlText(value) {
  return String(value).replaceAll("&", "&amp;").replaceAll("<", "&lt;").replaceAll(">", "&gt;");
}
function worksheet(records, widths) {
  const cols = widths.map((width,i)=>`<col min="${i+1}" max="${i+1}" width="${width}" customWidth="1"/>`).join("");
  const rows = records.map((row,i)=>{
    const cells = row.map((value,j)=>{
      if (value == null) return "";
      const ref = String.fromCharCode(65+j)+(i+1);
      if (typeof value === "number") return `<c r="${ref}" s="2"><v>${value}</v></c>`;
      return `<c r="${ref}" s="${i===0?1:0}" t="inlineStr"><is><t>${xmlText(value)}</t></is></c>`;
    }).join("");
    return `<row r="${i+1}">${cells}</row>`;
  }).join("");
  const end = String.fromCharCode(64+widths.length)+records.length;
  return `<worksheet xmlns="${excelNS}"><sheetViews><sheetView workbookViewId="0"><pane ySplit="1" topLeftCell="A2" activePane="bottomLeft" state="frozen"/></sheetView></sheetViews><cols>${cols}</cols><sheetData>${rows}</sheetData><autoFilter ref="A1:${end}"/></worksheet>`;
}
function exportBook(day,cut,selectedIssue) {
  const z = new JSZip();
  const sheets = ["Proyección","Jornada"];
  const forecasts=day.forecasts[cut];
  const event=selectedIssue||availableIssues(day,cut).at(-1);
  const issued=event?localLabel(event.issued):intervalStamp(day.date,cut);
  const first=availableIssues(day,cut)[0];
  const todayIssued=first?localLabel(first.issued):intervalStamp(day.date,cut);
  const projection=[["Emisión (GT)","Inicio objetivo (GT)","Fin objetivo (GT)","Período","Programa (MW)","Proyección vigente (MW)","Preliminar (MW)","Ridge (MW)","Versión del programa","Recepción (GT)","Aviso anticipado"]];
  forecasts.forEach((value,offset)=>{
    const h=cut+offset;
    projection.push([todayIssued,intervalStamp(day.date,h),intervalStamp(day.date,h+1),"Hoy",day.program[h],value,null,value,day.today_version||"Original de apertura",null,null]);
  });
  if(event){
    const {plan,pre,projection:active}=nextValues(day,event);
    for(let h=0;h<24;h++)projection.push([issued,intervalStamp(day.next_date,h),intervalStamp(day.next_date,h+1),"Mañana",plan?.program[h],active?.[h],pre?.[h],event.corrected?.[h],plan?.version,plan?localLabel(plan.received_at):null,advanceNotices(pre?.[h],event.corrected?.[h],plan?.program[h]).join(" / ")]);
  }
  const alternatives=Object.entries(event?.models||{});
  for(const [name,curve] of alternatives){
    projection[0].push(name+" (MW)");
    for(let i=1;i<projection.length;i++)projection[i].push(curve[i-1]);
  }
  const label=day.source==="amm"?"DEM SNI · AMM":day.source==="synthetic"?"Sintéticos":day.simulated?"Reproducción":"Operativa";
  const log=[["Corte consultado (GT)","Objetivo (GT)","Emisión a 1 h (GT)","Programa (MW)","Real conocido (MW)","Pronóstico a 1 h (MW)",day.source==="amm"?"Desvío >5 % frente al programa vigente":"Aviso observado >5 %","Datos"]];
  day.program.forEach((value,h)=>{
    const actual=h<cut?day.readings[h].actual:null;
    const issuance=availableIssues(day,h)[0];
    log.push([issued,intervalStamp(day.date,h),h<=cut?(issuance?localLabel(issuance.issued):day.source==="amm"?null:intervalStamp(day.date,h)):null,value,actual,h<=cut?day.forecasts[h]?.[0]:null,actual==null||!Number.isFinite(value)?null:exceeded(actual,value)?"Sí":"Sin aviso",label]);
  });
  z.file("xl/worksheets/sheet1.xml",worksheet(projection,[24,24,24,12,19,26,21,18,24,24,39,...alternatives.map(()=>22)]));
  z.file("xl/worksheets/sheet2.xml",worksheet(log,[24,24,24,20,23,28,23,19]));
  z.file("xl/styles.xml",`<styleSheet xmlns="${excelNS}"><fonts count="2"><font><sz val="11"/><name val="Calibri"/></font><font><b/><sz val="11"/><color rgb="FFFFFFFF"/><name val="Calibri"/></font></fonts><fills count="3"><fill><patternFill patternType="none"/></fill><fill><patternFill patternType="gray125"/></fill><fill><patternFill patternType="solid"><fgColor rgb="FF17564B"/><bgColor indexed="64"/></patternFill></fill></fills><borders count="1"><border/></borders><cellStyleXfs count="1"><xf/></cellStyleXfs><cellXfs count="3"><xf xfId="0"/><xf xfId="0" fontId="1" fillId="2" applyFont="1" applyFill="1"/><xf xfId="0" numFmtId="4" applyNumberFormat="1"/></cellXfs><cellStyles count="1"><cellStyle name="Normal" xfId="0" builtinId="0"/></cellStyles></styleSheet>`);
  z.file("xl/workbook.xml",`<workbook xmlns="${excelNS}" xmlns:r="${officeRel}"><sheets>${sheets.map((name,i)=>`<sheet name="${name}" sheetId="${i+1}" r:id="rId${i+1}"/>`).join("")}</sheets></workbook>`);
  const relationship=(i,type,target)=>`<Relationship Id="rId${i}" Type="${officeRel}/${type}" Target="${target}"/>`;
  z.file("_rels/.rels",`<Relationships xmlns="${relNS}">${relationship(1,"officeDocument","xl/workbook.xml")}</Relationships>`);
  z.file("xl/_rels/workbook.xml.rels",`<Relationships xmlns="${relNS}">${relationship(1,"worksheet","worksheets/sheet1.xml")}${relationship(2,"worksheet","worksheets/sheet2.xml")}${relationship(3,"styles","styles.xml")}</Relationships>`);
  const override=(name,type)=>`<Override PartName="/xl/${name}" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.${type}+xml"/>`;
  z.file("[Content_Types].xml",`<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Default Extension="xml" ContentType="application/xml"/>${override("workbook.xml","sheet.main")}${override("styles.xml","styles")}${override("worksheets/sheet1.xml","worksheet")}${override("worksheets/sheet2.xml","worksheet")}</Types>`);
  return z.generateAsync({type:"uint8array",compression:"DEFLATE"});
}
async function downloadForecast() {
  const day=data, selected=cut;
  if (!day.forecasts[selected]?.length) return;
  try {
    const edition=activeIssue(day,selected);
    const bytes=await exportBook(day,selected,edition);
    const url=URL.createObjectURL(new Blob([bytes],{type:"application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"}));
    const a=document.createElement("a");
    const time=edition?edition.issued.slice(11,19).replaceAll(":",""):String(selected).padStart(2,"0")+"00";
    a.href=url;a.download=`Pulso_${day.date}_${time}_${availableIssues(day,selected).indexOf(edition)+1}.xlsx`;
    document.body.appendChild(a);a.click();a.remove();
    setTimeout(()=>URL.revokeObjectURL(url),30000);
  } catch {
    byId("status").textContent="No se pudo preparar el archivo Excel. Vuelve a intentar la descarga.";
  }
}
