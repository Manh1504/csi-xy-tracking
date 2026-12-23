"use strict";
const $ = id => document.getElementById(id);
let generation=0, last=-1, run="", rawMode=false, calibrating=false, frozen=null, points=[], picture=null;
let times=[], lastRaw=0;
const requests={};
let recording=null, recordingUnavailable="Đang kết nối…", recordingAction=null, recordingError="", recordingVersion=0;
let tracking={}, scene={records:[]};
const sleep=ms=>new Promise(r=>setTimeout(r,ms));
function status(text,cls=""){ $("status").textContent=text; $("status").className="pill "+cls; }
function titledText(id,text){
  const el=$(id);
  if(el.textContent!==text)el.textContent=text;
  if(el.title!==text)el.title=text;
}
function showImage(data){
  $("image").src="data:image/jpeg;base64,"+data; $("image").hidden=false; $("empty").hidden=true;
}
function clearImage(text){
  $("image").removeAttribute("src"); $("image").hidden=true; $("empty").textContent=text; $("empty").hidden=false;
}
async function call(path,opts={},channel="viewer") {
  const gen=generation, c=new AbortController(); requests[channel]=c;
  const timer=setTimeout(()=>c.abort(),5000);
  try {
    const r=await fetch(path,{...opts,cache:"no-store",headers:{...opts.headers},signal:c.signal});
    const body=await r.json().catch(e=>{if(r.ok)throw e;return null;});
    if(gen!==generation) throw new Error("cancelled");
    if(!r.ok){const e=new Error(body?.error||("HTTP "+r.status)); e.code=r.status; e.recording=body?.recording; throw e;}
    return body;
  } finally { clearTimeout(timer); if(requests[channel]===c)delete requests[channel]; }
}
const csiLabels={idle:"Chưa ghi CSI",running:"Đang nhận dữ liệu",waiting_csi:"Đang chờ CSI",model_missing:"Thiếu model CSI",model_error:"Lỗi model CSI",source_unavailable:"Không có nguồn CSI",disabled:"Đã tắt",stale:"Dữ liệu CSI quá cũ"};
const fusionLabels={csi_idle:"Chưa ghi CSI",merged:"Đã hợp nhất",frame_unconfirmed:"Chưa xác nhận chung hệ tọa độ",camera_unavailable:"Camera chưa có tọa độ",camera_ambiguous:"Không xác định được một người hợp lệ",csi_unavailable:"CSI không khả dụng",out_of_sync:"Lệch thời gian",out_of_bounds:"Ngoài vùng tọa độ"};
const hasXY=p=>Number.isFinite(p?.x_m)&&Number.isFinite(p?.y_m);
const hasDimensions=cal=>Number.isFinite(cal?.width_m)&&cal.width_m>0&&Number.isFinite(cal?.depth_m)&&cal.depth_m>0;
const metric=(value,unit,digits)=>Number.isFinite(value)?(digits==null?value:value.toFixed(digits))+" "+unit:"—";
function showResults(csi,fusion,empty="Chưa có dữ liệu"){
  for(const [id,result,labels,ready] of [["csi",csi,csiLabels,"running"],["fusion",fusion,fusionLabels,"merged"]]){
    const state=$(id+"-status"), p=result?.position;
    titledText(id+"-status",Object.hasOwn(labels,result?.status)?labels[result.status]:result?.status??empty);
    state.className="pill"+(result?.status===ready?" live":result?.status?" warn":"");
    titledText(id+"-x",hasXY(p)?metric(p.x_m,"m",3):"—");
    titledText(id+"-y",hasXY(p)?metric(p.y_m,"m",3):"—");
    titledText(id+"-time",hasXY(p)?metric(p.timestamp_ms,"ms"):"—");
  }
  titledText("fusion-delta",metric(fusion?.delta_ms,"ms"));
  titledText("fusion-distance",metric(fusion?.distance_m,"m",3));
}
function renderRecording(){
  const active=recording?.active;
  const label=recordingAction?(recordingAction==="start"?"Đang bắt đầu…":"Đang dừng…"):
    active===true?"Đang ghi CSI":active===false?"Không ghi CSI":recordingUnavailable;
  titledText("record-status",label);
  $("record-status").className="pill"+(recordingAction||active==null?" warn":active?" live":"");
  titledText("record-count",Number.isFinite(recording?.packets)?metric(recording.packets,"gói CSI"):"— gói CSI");
  titledText("record-message",[recordingError,recording?.error].filter(Boolean).join(" · "));
  $("record-start").disabled=!!recordingAction||active!==false;
  $("record-stop").disabled=!!recordingAction||active!==true;
}
function renderMap(){
  mapDraw(scene.calibration,scene.records,tracking.csi?.aligned?tracking.csi.position:null,tracking.fusion?.position);
}
function setTracking(csi,fusion,message){
  tracking={csi,fusion};
  showResults(csi,fusion,message);
}
async function changeRecording(action){
  if(recordingAction||recording?.active!==(action==="stop"))return;
  const gen=generation;
  recordingAction=action;recordingError="";renderRecording();
  try{
    const body=await call("/recording",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({action})},"recording");
    if(gen!==generation)return;
    recording=body.recording??null;
    recordingUnavailable="Ghi CSI không khả dụng";
  }catch(e){
    if(gen!==generation)return;
    recording=e.recording??null;
    recordingUnavailable="Chờ xác nhận trạng thái";
    recordingError=e.name==="AbortError"?"Hết thời gian chờ phản hồi ghi CSI.":e.message;
  }finally{
    // Ignore snapshots requested before or during this mutation, even on failure.
    recordingVersion++;recordingAction=null;
    if(gen===generation){
      if(recording?.active===false)setTracking({status:"idle"},{status:"csi_idle"});
      else setTracking(null,null,recording?.active?"Đang chờ dữ liệu CSI":"Chờ xác nhận trạng thái");
      renderMap();
    }
    renderRecording();
  }
}
$("record-start").onclick=()=>changeRecording("start");
$("record-stop").onclick=()=>changeRecording("stop");
function mapDraw(cal,records,csi,fusion){
  const canvas=$("map"), ctx=canvas.getContext("2d"), s=520, pad=53;
  const W=cal?.width_m, D=cal?.depth_m;
  ctx.clearRect(0,0,s,s); ctx.fillStyle="#fff";ctx.fillRect(0,0,s,s);
  if(!hasDimensions(cal)){ctx.fillStyle="#65758a";ctx.font="16px system-ui";ctx.textAlign="center";ctx.textBaseline="middle";ctx.fillText("Chưa có vùng tọa độ calibration",s/2,s/2);return;}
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
  function marker(r,color,radius,label){
    if(!hasXY(r)||r.x_m<0||r.y_m<0||r.x_m>W||r.y_m>D)return;
    const xx=x+r.x_m*scale,yy=y+r.y_m*scale;
    ctx.beginPath();ctx.arc(xx,yy,radius,0,Math.PI*2);
    if(label){
      ctx.fillStyle=color;ctx.fill();
      ctx.fillStyle="#183d34";ctx.font="bold 12px system-ui";ctx.fillText(label,Math.max(28,Math.min(s-28,xx)),Math.max(4,yy-31));
    }else{
      ctx.strokeStyle=color;ctx.lineWidth=3;ctx.stroke();
    }
  }
  // Concentric rings keep all three sources visible at the same coordinates.
  const colors=getComputedStyle(canvas);
  marker(fusion,colors.getPropertyValue("--fusion-color").trim(),16);
  marker(csi,colors.getPropertyValue("--csi-color").trim(),11);
  const cameraColor=colors.getPropertyValue("--camera-color").trim();
  for(const r of records)marker(r,cameraColor,6,"ID "+r.track_id);
}
function table(records,message="Không có người hợp lệ trong ROI"){
  const body=$("rows");body.replaceChildren();
  if(!records.length){const tr=body.insertRow(),td=tr.insertCell();td.colSpan=3;td.textContent=message;return;}
  for(const r of records){const tr=body.insertRow();for(const value of [r.track_id,r.x_m.toFixed(3),r.y_m.toFixed(3)])tr.insertCell().textContent=value;}
}
function updateCamera(s){
  const valid=s.status==="running", visual=["running","uncalibrated","calibration_mismatch"].includes(s.status);
  const labels={running:"Đang nhận dữ liệu",uncalibrated:"Chưa calibration",calibration_mismatch:"Sai độ phân giải calibration",source_lost:"Mất camera",starting:"Đang khởi động",stale:"Frame quá cũ",model_error:"Lỗi model",camera_unavailable:"Camera không khả dụng"};
  const records=valid&&Array.isArray(s.records)?s.records.filter(hasXY):[];
  status(labels[s.status]||s.status,valid?"live":"warn");
  $("camera").textContent=visual?"USB 01":"—";
  $("count").textContent=valid?records.length:"—";
  $("age").textContent=s.frame_age_ms==null?"—":s.frame_age_ms+" ms";
  $("frame").textContent="Frame "+(s.frame_id??"—");$("stamp").textContent=s.captured_at||"—";
  $("calstate").textContent=hasDimensions(s.calibration)?"Calibration: test":"Chưa calibration";
  scene={calibration:s.calibration,records};table(records,valid?undefined:"Chưa có tọa độ hợp lệ");
  if(!rawMode && !frozen){
    if(s.image_jpeg)showImage(s.image_jpeg);
    else if(!s.unchanged||!visual)clearImage(labels[s.status]||"Chờ frame");
  }
  if(s.image_jpeg && (last!==s.frame_id||run!==s.run_id)){
    if(run!==s.run_id)times=[];
    times.push(performance.now());
  }
  times=visual?times.filter(t=>performance.now()-t<3000):[];
  $("rate").textContent=times.length?String((times.length/3).toFixed(1)):"—";
  if(visual){last=s.frame_id;run=s.run_id;}else{last=-1;run="";}
}
function disconnectViewer(message="Đã ngắt"){
  generation++;requests.viewer?.abort();requests.calibration?.abort();last=-1;run="";rawMode=false;times=[];
  calibrating=false;frozen=null;points=[];$("calbox").hidden=true;$("calCanvas").hidden=true;
  $("mode").disabled=$("freeze").disabled=true;$("mode").textContent="Ảnh gốc";
  ["camera","count","age","rate","stamp"].forEach(x=>$(x).textContent="—");$("frame").textContent="Frame —";
  $("calstate").textContent="Chưa calibration";status(message);clearImage(message);table([],"Chưa có dữ liệu");
  scene={records:[]};setTracking(null,null,message);renderMap();
  recording=null;recordingUnavailable=message;recordingError="";renderRecording();
}
async function loop(gen){
  while(gen===generation){
    const version=recordingVersion, wasCalibrating=calibrating;
    const useTracking=()=>!recordingAction&&version===recordingVersion;
    try{
      const wasRaw=rawMode;
      const s=await call("/combined?after_frame_id="+(last??-1));
      if(gen!==generation)return;
      if(useTracking()){
        recording=s.recording??null;recordingUnavailable="Ghi CSI không khả dụng";
        if(recording?.active===false||s.csi?.status==="idle")setTracking({status:"idle"},{status:"csi_idle"});
        else setTracking(s.csi,s.fusion?.status==="csi_idle"?{status:"csi_idle"}:s.fusion);
        renderRecording();
      }
      if(calibrating||wasCalibrating){
        if(calibrating){scene={calibration:s.calibration,records:[]};renderMap();last=s.frame_id??-1;await sleep(250);}
        continue;
      }
      // If AI restarted with the same frame id, force a fresh image next request.
      const restarted=run&&s.run_id!==run&&s.unchanged;
      updateCamera(restarted?{...s,unchanged:false}:s);
      renderMap();
      if(restarted){last=-1;run="";}
      if(wasRaw&&!rawMode&&!s.image_jpeg)last=-1;
      if(rawMode && performance.now()-lastRaw>=140){
        try{
          const raw=await call("/raw"); if(gen!==generation||calibrating||!rawMode)continue;
          showImage(raw.image_jpeg);
        }catch(e){
          if(gen!==generation||calibrating||!rawMode)continue;
          if(e.code===403)throw e;
          clearImage("Ảnh gốc không khả dụng");
        }
        lastRaw=performance.now();
      }
      if(!s.image_jpeg&&!s.unchanged)await sleep(rawMode?150:300);
      else if(s.unchanged&&!rawMode&&!restarted)await sleep(50);
      else if(rawMode)await sleep(25);
    }catch(e){
      if(gen!==generation)return;
      if(e.code===403){disconnectViewer("Chỉ truy cập qua localhost hoặc SSH tunnel");return;}
      if(useTracking()){
        recording=null;recordingUnavailable="Mất kết nối";renderRecording();setTracking(null,null,"Mất kết nối");
      }
      if(!calibrating){
        status("Chờ kết nối lại","warn");clearImage("Không nhận được frame mới");scene={records:[]};table([],"Mất kết nối");
        $("calstate").textContent="Chưa calibration";
        $("count").textContent=$("age").textContent=$("rate").textContent=$("camera").textContent="—";$("frame").textContent="Frame —";$("stamp").textContent="—";last=-1;run="";
      }
      renderMap();
      await sleep(500);
    }
  }
}
$("mode").onclick=()=>{if(calibrating)return;rawMode=!rawMode;last=-1;$("mode").textContent=rawMode?"Tracking":"Ảnh gốc";};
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
  if(calibrating)return;
  // Freeze the camera view, not the CSI/recording poll.
  const gen=generation;calibrating=true;$("mode").disabled=$("freeze").disabled=true;
  try{
    const raw=await call("/raw",{},"calibration");if(gen!==generation)return;
    frozen=raw;points=[];picture=new Image();
    picture.onload=()=>{if(gen!==generation||!frozen)return;$("image").hidden=true;$("empty").hidden=true;$("calCanvas").hidden=false;$("calbox").hidden=false;renderCal();};
    picture.onerror=()=>{if(gen===generation&&frozen)resume("Không đọc được ảnh");};
    picture.src="data:image/jpeg;base64,"+frozen.image_jpeg;
    status("Calibration: ảnh đã đóng băng","warn");scene={calibration:scene.calibration,records:[]};renderMap();table([],"Đang calibration");$("count").textContent=$("age").textContent=$("rate").textContent="—";
  }catch(e){if(gen===generation){calibrating=false;last=-1;$("mode").disabled=$("freeze").disabled=false;status(e.message,"warn");}}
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
  calibrating=false;frozen=null;points=[];picture=null;$("calCanvas").hidden=true;$("calbox").hidden=true;$("mode").disabled=$("freeze").disabled=false;
  last=-1;rawMode=false;$("mode").textContent="Ảnh gốc";clearImage(message);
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
    await call("/calibration",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(body)},"calibration");
    if(gen===generation)resume("Đã lưu calibration; chờ frame mới");
  }catch(e){if(gen===generation){$("calmsg").textContent=e.code===403?"Chỉ cho phép calibration tại localhost.":e.message;$("save").disabled=false;}}
  finally{$("cancel").disabled=false;}
};
function connect(){
  $("mode").disabled=$("freeze").disabled=false;
  status("Đang kết nối");recordingUnavailable="Đang kết nối…";renderRecording();loop(generation);
}
window.addEventListener("pagehide",()=>disconnectViewer());
window.addEventListener("pageshow",e=>{if(e.persisted)connect();});
renderMap();connect();
