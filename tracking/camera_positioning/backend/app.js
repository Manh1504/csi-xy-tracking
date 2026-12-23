"use strict";
const $ = id => document.getElementById(id);
let generation=0, controller=null, last=-1, run="", rawMode=false, frozen=null, points=[], picture=null;
let times=[], lastRaw=0;
const sleep=ms=>new Promise(r=>setTimeout(r,ms));
function status(text,cls=""){ $("status").textContent=text; $("status").className="pill "+cls; }
function showImage(data){
  $("image").src="data:image/jpeg;base64,"+data; $("image").hidden=false; $("empty").hidden=true;
}
function clearImage(text){
  $("image").removeAttribute("src"); $("image").hidden=true; $("empty").textContent=text; $("empty").hidden=false;
}
async function call(path,opts={},gen=generation) {
  const c=new AbortController(); controller=c;
  const timer=setTimeout(()=>c.abort(),5000);
  try {
    const r=await fetch(path,{...opts,cache:"no-store",headers:{...opts.headers},signal:c.signal});
    const body=await r.json();
    if(gen!==generation) throw new Error("cancelled");
    if(!r.ok){const e=new Error(body.error||("HTTP "+r.status)); e.code=r.status; throw e;}
    return body;
  } finally { clearTimeout(timer); if(controller===c)controller=null; }
}
function mapDraw(cal,records){
  const canvas=$("map"), ctx=canvas.getContext("2d"), s=520, pad=53;
  const W=cal?.width_m, D=cal?.depth_m;
  ctx.clearRect(0,0,s,s); ctx.fillStyle="#fff";ctx.fillRect(0,0,s,s);
  if(!W||!D){ctx.fillStyle="#65758a";ctx.font="16px system-ui";ctx.textAlign="center";ctx.fillText("Chưa có vùng tọa độ",s/2,s/2);return;}
  const scale=(s-2*pad)/Math.max(W,D), w=W*scale,h=D*scale,x=pad+(s-2*pad-w)/2,y=pad+(s-2*pad-h)/2;
  ctx.fillStyle="#f7fafc";ctx.fillRect(x,y,w,h);ctx.strokeStyle="#dce5ed";ctx.lineWidth=1;
  ctx.font="12px system-ui";ctx.fillStyle="#52687e";ctx.textAlign="center";ctx.textBaseline="top";
  for(let i=0;i<=4;i++){
    let xx=x+w*i/4, yy=y+h*i/4;
    ctx.beginPath();ctx.moveTo(xx,y);ctx.lineTo(xx,y+h);ctx.stroke();
    ctx.beginPath();ctx.moveTo(x,yy);ctx.lineTo(x+w,yy);ctx.stroke();
    ctx.fillText((W*i/4).toFixed(2).replace(/\.?0+$/,"")+" m",xx,y+h+8);
    ctx.textAlign="right";ctx.fillText((D*i/4).toFixed(2).replace(/\.?0+$/,""),x-9,yy-6);ctx.textAlign="center";
  }
  ctx.strokeStyle="#8aa2b5";ctx.strokeRect(x,y,w,h);
  ctx.fillStyle="#17765c";ctx.font="bold 13px system-ui";
  for(const [name,xx,yy] of [["A",x,y-22],["B",x+w,y-22],["C",x+w,y+h+26],["D",x,y+h+26]])ctx.fillText(name,xx,yy);
  for(const r of records){
    if(!Number.isFinite(r.x_m)||!Number.isFinite(r.y_m)||r.x_m<0||r.y_m<0||r.x_m>W||r.y_m>D)continue;
    const xx=x+r.x_m*scale,yy=y+r.y_m*scale;
    ctx.fillStyle="#cdece0";ctx.beginPath();ctx.arc(xx,yy,12,0,Math.PI*2);ctx.fill();
    ctx.fillStyle="#14785e";ctx.beginPath();ctx.arc(xx,yy,6,0,Math.PI*2);ctx.fill();
    ctx.fillStyle="#183d34";ctx.font="bold 12px system-ui";ctx.fillText("ID "+r.track_id,Math.max(28,Math.min(s-28,xx)),Math.max(4,yy-28));
  }
}
function table(records,message="Không có người hợp lệ trong ROI"){
  const body=$("rows");body.replaceChildren();
  if(!records.length){const tr=body.insertRow(),td=tr.insertCell();td.colSpan=3;td.textContent=message;return;}
  for(const r of records){const tr=body.insertRow();for(const value of [r.track_id,r.x_m.toFixed(3),r.y_m.toFixed(3)])tr.insertCell().textContent=value;}
}
function update(s){
  const valid=s.status==="running", visual=["running","uncalibrated","calibration_mismatch"].includes(s.status);
  const labels={running:"Đang nhận dữ liệu",uncalibrated:"Chưa calibration",calibration_mismatch:"Sai độ phân giải calibration",source_lost:"Mất camera",starting:"Đang khởi động",stale:"Frame quá cũ",model_error:"Lỗi model"};
  status(labels[s.status]||s.status,valid?"live":"warn");
  $("camera").textContent=visual?"USB 01":"—";
  $("count").textContent=valid?s.records.length:"—";
  $("age").textContent=s.frame_age_ms==null?"—":s.frame_age_ms+" ms";
  $("frame").textContent="Frame "+(s.frame_id??"—");$("stamp").textContent=s.captured_at||"—";
  $("calstate").textContent=s.calibration?"Calibration: test":"Chưa calibration";
  const records=valid?s.records:[];
  mapDraw(s.calibration,records);table(records,valid?undefined:"Chưa có tọa độ hợp lệ");
  if(!rawMode && !frozen){
    if(s.image_jpeg)showImage(s.image_jpeg);
    else if(!s.unchanged||!visual)clearImage(labels[s.status]||"Chờ frame");
  }
  if(s.image_jpeg && (last!==s.frame_id||run!==s.run_id)){
    if(run!==s.run_id)times=[];
    times.push(performance.now());
  }
  times=times.filter(t=>performance.now()-t<3000);
  $("rate").textContent=times.length?String((times.length/3).toFixed(1)):"—";
  if(visual){last=s.frame_id;run=s.run_id;}else{last=-1;run="";}
}
function stop(message="Đã ngắt"){
  generation++;controller?.abort();controller=null;last=-1;run="";rawMode=false;times=[];
  frozen=null;points=[];$("calbox").hidden=true;$("calCanvas").hidden=true;
  $("mode").disabled=$("freeze").disabled=true;$("mode").textContent="Ảnh gốc";
  ["camera","count","age","rate","stamp"].forEach(x=>$(x).textContent="—");$("frame").textContent="Frame —";
  $("calstate").textContent="Chưa calibration";status(message);clearImage(message);mapDraw(null,[]);table([],"Chưa có dữ liệu");
}
async function loop(gen){
  while(gen===generation){
    if(frozen){await sleep(100);continue;}
    try{
      const s=await call("/view?after_frame_id="+(last??-1),{},gen);
      if(gen!==generation||frozen)continue;
      // If AI restarted with the same frame id, force a fresh image next request.
      if(run&&s.run_id!==run&&s.unchanged){last=-1;run="";continue;}
      update(s);
      if(rawMode && performance.now()-lastRaw>=140){
        const raw=await call("/raw",{},gen); if(gen!==generation||frozen||!rawMode)continue;
        showImage(raw.image_jpeg);lastRaw=performance.now();
      }
      // When no frame exists the AI returns immediately. Avoid busy polling.
      if(!s.image_jpeg&&!s.unchanged)await sleep(rawMode?150:300);
      else if(rawMode)await sleep(25);
    }catch(e){
      if(gen!==generation)return;
      if(frozen)continue;
      if(e.code===403){stop("Chỉ truy cập qua localhost hoặc SSH tunnel");return;}
      status("Chờ kết nối lại","warn");clearImage("Không nhận được frame mới");mapDraw(null,[]);table([],"Mất kết nối");
      $("count").textContent=$("age").textContent=$("rate").textContent=$("camera").textContent="—";$("frame").textContent="Frame —";$("stamp").textContent="—";last=-1;run="";await sleep(500);
    }
  }
}
$("mode").onclick=()=>{if(frozen)return;rawMode=!rawMode;last=-1;$("mode").textContent=rawMode?"Tracking":"Ảnh gốc";};
function renderCal(){
  const c=$("calCanvas"),ctx=c.getContext("2d");
  if(!picture)return;
  c.width=picture.naturalWidth;c.height=picture.naturalHeight;ctx.drawImage(picture,0,0);
  ctx.strokeStyle="#ffe34f";ctx.fillStyle="#ffe34f";ctx.lineWidth=3;ctx.font="bold 20px system-ui";
  const coords=points.map(p=>[p[0]/frozen.image_size[0]*c.width,p[1]/frozen.image_size[1]*c.height]);
  ctx.beginPath();coords.forEach(([x,y],i)=>i?ctx.lineTo(x,y):ctx.moveTo(x,y));if(coords.length===4)ctx.closePath();ctx.stroke();
  coords.forEach(([x,y],i)=>{ctx.beginPath();ctx.arc(x,y,5,0,2*Math.PI);ctx.fill();ctx.fillText("ABCD"[i],x+8,y-8);});
  $("save").disabled=points.length!==4;$("calmsg").textContent=points.length===4?"Kiểm tra kích thước và thứ tự rồi lưu.":"Chọn điểm "+"ABCD"[points.length];
}
$("freeze").onclick=async()=>{
  if(frozen)return;
  // Stop the in-flight viewer loop while calibration is being read.
  const gen=++generation;controller?.abort();$("freeze").disabled=true;
  try{
    frozen=await call("/raw",{},gen);points=[];picture=new Image();
    picture.onload=()=>{if(gen!==generation||!frozen)return;$("image").hidden=true;$("empty").hidden=true;$("calCanvas").hidden=false;$("calbox").hidden=false;renderCal();};
    picture.onerror=()=>resume("Không đọc được ảnh");
    picture.src="data:image/jpeg;base64,"+frozen.image_jpeg;
    status("Calibration: ảnh đã đóng băng","warn");mapDraw(null,[]);table([],"Đang calibration");$("count").textContent=$("age").textContent=$("rate").textContent="—";
  }catch(e){if(gen===generation){frozen=null;$("freeze").disabled=false;status(e.message,"warn");loop(gen);}}
};
$("calCanvas").onclick=e=>{
  if(!frozen||points.length===4)return;
  const c=$("calCanvas"),r=c.getBoundingClientRect();
  // object-fit contain: convert CSS pixels through actual image rectangle.
  const ratio=Math.min(r.width/c.width,r.height/c.height),dw=c.width*ratio,dh=c.height*ratio;
  const x=(e.clientX-r.left-(r.width-dw)/2)/dw,y=(e.clientY-r.top-(r.height-dh)/2)/dh;
  if(x<0||x>=1||y<0||y>=1)return;
  points.push([x*frozen.image_size[0],y*frozen.image_size[1]]);renderCal();
};
$("reset").onclick=()=>{points=[];renderCal();};
function resume(message){
  frozen=null;points=[];picture=null;$("calCanvas").hidden=true;$("calbox").hidden=true;$("freeze").disabled=false;
  last=-1;rawMode=false;$("mode").textContent="Ảnh gốc";clearImage(message);loop(generation);
}
$("cancel").onclick=()=>resume("Đang kết nối lại");
$("save").onclick=async()=>{
  if(!frozen||points.length!==4)return;
  const w=Number($("width").value),d=Number($("depth").value);
  if(!(w>0&&d>0)){$("calmsg").textContent="Kích thước phải lớn hơn 0.";return;}
  $("save").disabled=$("cancel").disabled=true;
  const gen=generation;
  try{
    const body={run_id:frozen.run_id,source_epoch:frozen.source_epoch,image_size:frozen.image_size,points,width_m:w,depth_m:d};
    await call("/calibration",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(body)},gen);
    if(gen===generation)resume("Đã lưu calibration; chờ frame mới");
  }catch(e){if(gen===generation){$("calmsg").textContent=e.code===403?"Chỉ cho phép calibration tại localhost.":e.message;$("save").disabled=false;}}
  finally{$("cancel").disabled=false;}
};
window.addEventListener("pagehide",()=>stop());mapDraw(null,[]);
$("mode").disabled=$("freeze").disabled=false;
status("Đang kết nối");loop(generation);
