// Disposable contact sheet for reviewing the local camera input set. No source file modified.
const fs=require('node:fs'), sharp=require('sharp');
(async()=>{
 const [src,dest,columns="4",w="225",h="168"]=process.argv.slice(2);
 const rows=JSON.parse(fs.readFileSync(src,'utf8'));
 const W=Number(w),H=Number(h),C=Number(columns),N=Math.ceil(rows.length/C);
 const tiles=[];
 for(let i=0;i<rows.length;i++) {
    const row=rows[i],left=(i%C)*W, top=Math.trunc(i/C)*(H+21);
    const input=await sharp(fs.readFileSync(row.path)).resize(W-2,H,{fit:"contain",background:"#eee"}).png().toBuffer();
    tiles.push({input,left,top});
    const s=String(row.label||i+1).replaceAll("&","&amp;").replaceAll("<","&lt;");
    tiles.push({input:Buffer.from(`<svg width="${W}" height="21"><text x="3" y="16" font-size="14" font-family="sans-serif">${s}</text></svg>`),left,top:top+H});
 }
 await sharp({create:{width:W*C,height:(H+21)*N,channels:3,background:"white"}}).composite(tiles).png().toFile(dest);
})();
