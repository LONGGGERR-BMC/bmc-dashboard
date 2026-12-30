/*
 * mleak_web.c - built in web monitor of the mleak library.
 *
 * When MLEAK_WEB=1 the library starts a listener thread that answers a
 * small set of HTTP GET requests on a local address:
 *   /api/stats   process memory and tracker statistics as one JSON object
 *   /api/blocks  the live block list as one streamed JSON array
 *   /            the monitor page, one static HTML string with an inline
 *                script that polls both APIs and draws the RSS trend
 * Everything else is answered with a one line 404.
 *
 * The listener thread never allocates tracked memory: it is marked
 * untracked for its whole life and responses are rendered into fixed client
 * slots. A fixed capacity poll state machine handles multiple clients so a
 * slow or stuck client cannot block the accept loop or other clients. Each
 * client has its own request deadline and can be closed independently.
 */
//lijielong_BMC_20261209 +, add web monitor HTTP server.

#include <arpa/inet.h>
#include <errno.h>
#include <fcntl.h>
#include <pthread.h>
#include <poll.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <signal.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/time.h>
#include <time.h>
#include <unistd.h>

#include "mleak_internal.h"

/* Queue length of the listener socket. */
#define MLEAK_WEB_BACKLOG           8
/* Socket timeouts, a stuck client can stall one connection at most. */
#define MLEAK_WEB_SOCKET_TIMEOUT_SEC 5
/* Whole-request deadline, independent of a client dribbling bytes. */
#define MLEAK_WEB_REQUEST_DEADLINE_MS 10000
/* Cap of the request bytes read from a client. */
#define MLEAK_WEB_REQUEST_MAX       8192
/* Pause between listener retries, one message per retry, never a flood. */
#define MLEAK_WEB_RETRY_SLEEP_SEC   1
/* Stack buffer for one /proc/self/status read. */
#define MLEAK_WEB_STATUS_BUFFER     4096
/* Stack buffer for the JSON body of one response. */
#define MLEAK_WEB_SEND_BUFFER       1024
/* Stack buffer for one error message line, the longest message embeds a
   full 64 byte address plus the port and the errno, 256 always fits it. */
#define MLEAK_WEB_ERROR_BUFFER      256
/* Upper limit of the rows of one /api/blocks answer. */
#define MLEAK_WEB_MAX_ROWS          1000
/* Stack buffer for one JSON row of the block list. */
#define MLEAK_WEB_ROW_BUFFER        2048
/* Stack buffer for one escaped symbol or module name of a block row. */
#define MLEAK_WEB_ESCAPED_MAX       512
/* Stack buffer for one symbol or module name of a block row. */
#define MLEAK_WEB_NAME_MAX          192
/* Buffers of the first request line. */
#define MLEAK_WEB_METHOD_MAX        8
#define MLEAK_WEB_PATH_MAX          256
/* Stack buffer holding the bind address, kept in sync with mleak.c. */
#define MLEAK_WEB_ADDR_BUFFER       64
/* Bind loopback when a caller passes an empty address, for example the
   deferred fork restart path before the constructor state is available. */
//lijielong_BMC_20261221 +, fallback Web bind address for daemon fork paths.
//lijielong_BMC_20261221 +, expose the debug page on all interfaces by default.
#define MLEAK_WEB_DEFAULT_ADDR_STR  "0.0.0.0"
/* The sampler keeps this many samples in a ring buffer, one per interval,
   so the trend survives page reloads. */
#define MLEAK_WEB_HIST_MAX          360
#define MLEAK_WEB_SAMPLE_INTERVAL_SEC 10
#define MLEAK_WEB_LONG_HIST_MAX     4320
#define MLEAK_WEB_LONG_INTERVAL_SEC 60
#define MLEAK_WEB_LONG_WINDOW_SEC   (3 * 24 * 60 * 60)
#define MLEAK_WEB_HISTORY_VERSION   1
#define MLEAK_WEB_HISTORY_PATH_MAX  256
#define MLEAK_WEB_HISTORY_CHUNK_ROWS 64
#define MLEAK_WEB_HISTORY_DEFAULT_DIR "/conf/mleak"

/* Response header of the JSON answers, HTTP/1.0 without content length,
   the body ends when the connection closes. */
#define MLEAK_WEB_JSON_HEAD \
    "HTTP/1.0 200 OK\r\nContent-Type: application/json\r\n" \
    "Cache-Control: no-store\r\nConnection: close\r\n\r\n"
/* One line answer for unknown paths. */
#define MLEAK_WEB_NOT_FOUND \
    "HTTP/1.0 404 Not Found\r\nContent-Type: text/plain\r\n" \
    "Connection: close\r\n\r\nnot found\n"
/* Response header of the monitor page. */
#define MLEAK_WEB_HTML_HEAD \
    "HTTP/1.0 200 OK\r\nContent-Type: text/html; charset=utf-8\r\n" \
    "Cache-Control: no-store, no-cache, must-revalidate, max-age=0\r\n" \
    "Pragma: no-cache\r\nExpires: 0\r\n" \
    "Connection: close\r\n\r\n"
/* The monitor page, plain HTML plus inline script, no third party files.
   The page polls the APIs every ten seconds and draws a two line trend of
   the last 360 samples: the leak bytes (it always climbs) and the VmRSS
   (the real memory pressure). The samples live in a server side ring
   buffer fed by its own sampler thread, /api/history serves the whole
   series, so a page reload keeps the trend. The plot carries labelled
   axes and a hover readout, the cards include the leak rate per minute
   and the block table sorts by header click and filters by substring. */
#define MLEAK_WEB_INDEX_HTML \
    "<!DOCTYPE html>\n" \
    "<html>\n" \
    "<head>\n" \
    "<meta charset='utf-8'>\n" \
    "<meta name='viewport' content='width=device-width,initial-scale=1'>\n" \
    "<title>内存泄漏监控</title>\n" \
    "<style>\n" \
    ":root{--bg:#0b0e14;--panel:#151a23;--panel2:#1b2230;--line:#2a3446;" \
    "--text:#e6e9ef;--muted:#8b95a7;--blue:#5aa9ff;--green:#4fd1a5;" \
    "--amber:#f5b942;--red:#f4646c}\n" \
    "*{box-sizing:border-box}\n" \
    "body{font-family:system-ui,'Segoe UI',Arial,sans-serif;" \
    "background:radial-gradient(1200px 600px at 20% -10%,#16243a 0%,var(--bg) 60%);" \
    "color:var(--text);margin:0 auto;padding:28px 32px 48px;max-width:1440px;" \
    "min-height:100vh}\n" \
    "header{display:flex;align-items:center;gap:14px;margin-bottom:22px;" \
    "padding-bottom:18px;border-bottom:1px solid var(--line)}\n" \
    ".logo{width:38px;height:38px;border-radius:10px;background:linear-gradient(135deg,var(--blue),#7b6cf6);" \
    "display:flex;align-items:center;justify-content:center;font-weight:700;font-size:18px;color:#fff}\n" \
    "h1{font-size:20px;font-weight:650;margin:0;letter-spacing:.3px}\n" \
    "#target{display:block;font-size:13px;font-weight:400;color:var(--muted);margin-top:3px}\n" \
    "#lost{color:var(--red);font-size:13px;display:none}\n" \
    ".cards{display:grid;grid-template-columns:repeat(7,minmax(0,1fr));gap:12px}\n" \
    ".card{background:linear-gradient(160deg,var(--panel2),var(--panel));" \
    "border:1px solid var(--line);border-radius:12px;padding:14px 15px;" \
    "box-shadow:0 2px 12px rgba(0,0,0,.18);position:relative;overflow:hidden}\n" \
    ".card:before{content:'';position:absolute;left:0;top:0;bottom:0;width:3px;" \
    "background:var(--blue);opacity:.85}\n" \
    ".card:nth-child(3):before,.card:nth-child(5):before{background:var(--green)}\n" \
    ".card:nth-child(6):before{background:var(--amber)}\n" \
    ".card .lbl{font-size:10px;color:var(--muted);text-transform:uppercase;" \
    "letter-spacing:.8px;white-space:nowrap}\n" \
    ".card .val{font-family:ui-monospace,SFMono-Regular,Menlo,monospace;" \
    "font-size:20px;font-weight:650;margin-top:6px;white-space:nowrap}\n" \
    ".panel{background:var(--panel);border:1px solid var(--line);border-radius:12px;" \
    "padding:18px 20px;margin-top:16px;box-shadow:0 2px 12px rgba(0,0,0,.18)}\n" \
    ".panel h2{font-size:11px;color:var(--muted);text-transform:uppercase;" \
    "letter-spacing:1px;margin:0 0 14px;font-weight:600}\n" \
    "canvas{display:block;width:100%;height:auto}\n" \
    ".legend{font-size:12px;color:var(--muted);margin-top:10px}\n" \
    ".legend i{display:inline-block;width:10px;height:10px;border-radius:2px;" \
    "margin:0 5px 0 14px;vertical-align:middle}\n" \
    ".legend i:first-child{margin-left:0}\n" \
    "table{border-collapse:collapse;width:100%;font-family:ui-monospace,Menlo,monospace;" \
    "font-size:12px}\n" \
    "td,th{border-bottom:1px solid var(--line);padding:7px 10px;text-align:left}\n" \
    "th{color:var(--muted);font-size:10px;text-transform:uppercase;letter-spacing:.6px;" \
    "position:sticky;top:0;background:var(--panel);cursor:pointer}\n" \
    "tbody tr:hover{background:var(--panel2)}\n" \
    "td:nth-child(2){color:var(--green)}\n" \
    "td:nth-child(4){color:var(--blue)}\n" \
    "#trunc{color:var(--amber);font-size:12px;margin:10px 0 0}\n" \
    "#flt{background:var(--bg);border:1px solid var(--line);border-radius:8px;" \
    "color:var(--text);padding:8px 12px;font-family:ui-monospace,Menlo,monospace;" \
    "font-size:12px;margin-bottom:10px;width:320px;outline:none}\n" \
    "#flt:focus{border-color:var(--blue)}\n" \
    "#hover{margin-left:18px;color:var(--blue);font-family:ui-monospace,Menlo,monospace}\n" \
    ".trend-grid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:16px;align-items:start}\n" \
    ".report-card{min-width:0;background:#fff;border:1px solid #D9D9D9;border-radius:8px;padding:10px 12px 8px;box-shadow:0 2px 8px rgba(31,41,55,.06)}\n" \
    ".report-head{display:flex;align-items:center;justify-content:space-between;gap:10px;padding-bottom:7px;margin-bottom:8px;border-bottom:1px solid #f0f1f3}\n" \
    ".report-title{min-width:0;color:#1F2937;font-size:13px;font-weight:650;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}\n" \
    ".report-legend{display:flex;align-items:center;gap:6px;background:#F7F8FA;border:1px solid #E5E7EB;border-radius:999px;padding:3px 8px;color:#374151;font-size:11px;font-weight:600}\n" \
    ".report-legend i{display:inline-block;width:16px;height:3px;border-radius:2px;background:#4EA1FF}\n" \
    ".report-canvas-wrap{position:relative;min-width:0}\n" \
    ".report-card canvas{display:block;width:100%;height:auto;background:#fff}\n" \
    ".report-foot{display:flex;align-items:center;justify-content:space-between;gap:10px;margin-top:6px;color:#6B7280;font-size:11px}\n" \
    ".report-unit{font-weight:600;white-space:nowrap}\n" \
    ".report-hover{min-width:160px;min-height:1em;text-align:right;color:#4EA1FF;font-family:ui-monospace,Menlo,monospace;word-break:break-all}\n" \
    ".report-empty{position:absolute;inset:0;display:none;align-items:center;justify-content:center;background:rgba(255,255,255,.94);color:#6B7280;font-size:13px}\n" \
    "@media(max-width:1100px){.trend-grid{grid-template-columns:1fr}}\n" \
    "@media(max-width:900px){.cards{grid-template-columns:repeat(3,1fr)}" \
    "body{padding:16px}}\n" \
    "</style>\n" \
    "</head>\n" \
    "<body>\n" \
    "<header>\n" \
    "<div class='logo'>M</div>\n" \
    "<div><h1>内存泄漏监控</h1><span id='target'>-</span></div>\n" \
    "<span id='lost' style='margin-left:auto'>(连接断开，显示最后的数据)</span>\n" \
    "</header>\n" \
    "<div class='cards'>\n" \
    "<div class='card'><div class='lbl'>监控进程</div>" \
    "<div class='val' id='proc' style='font-size:13px'>-</div></div>\n" \
    "<div class='card'><div class='lbl'>物理内存 VmRSS</div><div class='val' id='rss'>-</div></div>\n" \
    "<div class='card'><div class='lbl'>虚拟内存 VmSize</div><div class='val' id='vsize'>-</div></div>\n" \
    "<div class='card'><div class='lbl'>未释放字节</div><div class='val' id='lbytes'>-</div></div>\n" \
    "<div class='card'><div class='lbl'>内存净增长速率</div><div class='val' id='rate'>-</div></div>\n" \
    "<div class='card'><div class='lbl'>未释放块</div><div class='val' id='lblocks'>-</div></div>\n" \
    "<div class='card'><div class='lbl'>未追踪</div><div class='val' id='untr'>-</div></div>\n" \
    "</div>\n" \
    "<div class='panel'>\n" \
    "<h2>内存趋势</h2>\n" \
    "<div class='trend-grid'>\n" \
    "<div class='report-card'>\n" \
    "<div class='report-head'>\n" \
    "<div class='report-title'>最近 1 小时 未释放字节趋势 · 每 10 秒采样</div>\n" \
    "<div class='report-legend'><i style='background:#4EA1FF'></i>未释放字节</div>\n" \
    "</div>\n" \
    "<div class='report-canvas-wrap'>\n" \
    "<canvas id='trend-recent-leak' width='880' height='360'></canvas>\n" \
    "<div id='empty-trend-recent-leak' class='report-empty'>等待采样数据</div>\n" \
    "</div>\n" \
    "<div class='report-foot'>\n" \
    "<span class='report-unit'>Y 轴：未释放字节</span>\n" \
    "<span class='report-hover' id='hover-recent-leak'></span>\n" \
    "</div>\n" \
    "</div>\n" \
    "<div class='report-card'>\n" \
    "<div class='report-head'>\n" \
    "<div class='report-title'>最近 1 小时 RSS(kB)趋势 · 每 10 秒采样</div>\n" \
    "<div class='report-legend'><i style='background:#3FBF7F'></i>RSS(kB)</div>\n" \
    "</div>\n" \
    "<div class='report-canvas-wrap'>\n" \
    "<canvas id='trend-recent-rss' width='880' height='360'></canvas>\n" \
    "<div id='empty-trend-recent-rss' class='report-empty'>等待采样数据</div>\n" \
    "</div>\n" \
    "<div class='report-foot'>\n" \
    "<span class='report-unit'>Y 轴：RSS(kB)</span>\n" \
    "<span class='report-hover' id='hover-recent-rss'></span>\n" \
    "</div>\n" \
    "</div>\n" \
    "<div class='report-card'>\n" \
    "<div class='report-head'>\n" \
    "<div class='report-title'>最近 3 天 未释放字节趋势 · 每 1 分钟聚合</div>\n" \
    "<div class='report-legend'><i style='background:#4EA1FF'></i>未释放字节</div>\n" \
    "</div>\n" \
    "<div class='report-canvas-wrap'>\n" \
    "<canvas id='trend-long-leak' width='880' height='360'></canvas>\n" \
    "<div id='empty-trend-long-leak' class='report-empty'>等待采样数据</div>\n" \
    "</div>\n" \
    "<div class='report-foot'>\n" \
    "<span class='report-unit'>Y 轴：未释放字节</span>\n" \
    "<span class='report-hover' id='hover-long-leak'></span>\n" \
    "</div>\n" \
    "</div>\n" \
    "<div class='report-card'>\n" \
    "<div class='report-head'>\n" \
    "<div class='report-title'>最近 3 天 RSS(kB)趋势 · 每 1 分钟聚合</div>\n" \
    "<div class='report-legend'><i style='background:#3FBF7F'></i>RSS(kB)</div>\n" \
    "</div>\n" \
    "<div class='report-canvas-wrap'>\n" \
    "<canvas id='trend-long-rss' width='880' height='360'></canvas>\n" \
    "<div id='empty-trend-long-rss' class='report-empty'>等待采样数据</div>\n" \
    "</div>\n" \
    "<div class='report-foot'>\n" \
    "<span class='report-unit'>Y 轴：RSS(kB)</span>\n" \
    "<span class='report-hover' id='hover-long-rss'></span>\n" \
    "</div>\n" \
    "</div>\n" \
    "</div>\n" \
    "</div>\n" \
    "<div class='panel'>\n" \
    "<h2>未释放的内存块 · 按需刷新（不自动轮询，避免 100KB 请求堆积）</h2>\n" \
    "<input id='flt' placeholder='按函数名或模块过滤...'>" \
    "<button id='btn-refresh' style='background:var(--blue);color:#fff;border:0;" \
    "border-radius:6px;padding:8px 14px;cursor:pointer;margin-left:8px'>刷新块列表</button>\n" \
    "<p id='trunc'></p>\n" \
    "<table id='tbl'><thead><tr><th id='th-addr'>地址</th>" \
    "<th>原始分配时间</th><th id='th-size'>大小</th><th>原始函数</th>" \
    "<th>原始线程</th><th>最后重分配时间</th><th>最后重分配函数</th>" \
    "<th>最后重分配线程</th><th>模块</th>" \
    "</tr></thead><tbody></tbody></table>\n" \
    "</div>\n" \
    "<script>\n" \
    "var g_aLeak=[],g_aRss=[],g_aTimes=[],g_tBlocks=[],g_iInterval=10;\n" \
    "var g_aLongLeak=[],g_aLongRss=[],g_aLongTimes=[],g_iLongInterval=60;\n" \
    "var g_sSortCol='',g_bSortAsc=false,g_sFilter='';\n" \
    "var g_bTruncated=false,g_iShown=0,g_iTotal=0;\n" \
    "function esc(s){var d=document.createElement('div');d.textContent=s;" \
    "return d.innerHTML;}\n" \
    "function fmtBytes(n){\n" \
    " if(n<1024){return n+' B';}\n" \
    " if(n<1048576){return (n/1024).toFixed(1)+' KB';}\n" \
    " if(n<1073741824){return (n/1048576).toFixed(2)+' MB';}\n" \
    " return (n/1073741824).toFixed(2)+' GB';\n" \
    "}\n" \
    "function fmtAxis(n){\n" \
    " if(n<1024){return Math.round(n)+' B';}\n" \
    " if(n<1048576){return (n/1024).toFixed(1)+' KB';}\n" \
    " if(n<1073741824){return (n/1048576).toFixed(1)+' MB';}\n" \
    " return (n/1073741824).toFixed(1)+' GB';\n" \
    "}\n" \
    "function axisTime(sec){\n" \
    " if(sec<60){return sec+' s';}\n" \
    " if(sec<3600){return Math.round(sec/60)+' min';}\n" \
    " return Math.round(sec/3600)+' h';\n" \
    "}\n" \
    "function fmtClock(ts){\n" \
    " var d=new Date(ts*1000);\n" \
    " var h=('0'+d.getHours()).slice(-2);\n" \
    " var m=('0'+d.getMinutes()).slice(-2);\n" \
    " var s=('0'+d.getSeconds()).slice(-2);\n" \
    " return h+':'+m+':'+s;\n" \
    "}\n" \
    "function fmtFullClock(ts){\n" \
    " var d=new Date(ts*1000);\n" \
    " var mo=('0'+(d.getMonth()+1)).slice(-2);\n" \
    " var da=('0'+d.getDate()).slice(-2);\n" \
    " return mo+'-'+da+' '+fmtClock(ts);\n" \
    "}\n" \
    "function rangeOf(arr){\n" \
    " var i,lo=arr[0],hi=lo;\n" \
    " for(i=1;i<arr.length;i++){if(arr[i]<lo){lo=arr[i];}" \
    "if(arr[i]>hi){hi=arr[i];}}\n" \
    " return [lo,hi];\n" \
    "}\n" \
    "function drawSeries(x,arr,color,c,lo,hi){\n" \
    " var i,span=hi-lo;\n" \
    " x.strokeStyle=color;\n" \
    " x.beginPath();\n" \
    " for(i=0;i<arr.length;i++){\n" \
    "  var px=44+i*(c.width-134)/(arr.length-1);\n" \
    "  var py;\n" \
    "  if(0==span){py=(6+c.height-28)/2;}\n" \
    "  else{py=c.height-28-(c.height-34)*(arr[i]-lo)/span;}\n" \
    "  if(0==i){x.moveTo(px,py);}else{x.lineTo(px,py);}\n" \
    " }\n" \
    " x.stroke();\n" \
    "}\n" \
    "function drawSingleTrend(canvasId,values,times,interval,color,valueType,emptyId){\n" \
    " var c=document.getElementById(canvasId);\n" \
    " var empty=document.getElementById(emptyId);\n" \
    " var x=c.getContext('2d');\n" \
    " var i,lo=0,hi=0,span=0;\n" \
    " var left=74,right=22,top=18,bottom=96;\n" \
    " var plotW=c.width-left-right,plotH=c.height-top-bottom;\n" \
    " var unit=(valueType=='bytes')?'未释放字节':'RSS(kB)';\n" \
    " var maxv=(values.length<2)?1:rangeOf(values)[1];\n" \
    " lo=0;hi=(maxv<=0)?1:maxv*1.12;span=hi-lo;\n" \
    " x.fillStyle='#fff';x.fillRect(0,0,c.width,c.height);\n" \
    " x.strokeStyle='#d9d9d9';x.lineWidth=1;x.strokeRect(.5,.5,c.width-1,c.height-1);\n" \
    " x.strokeStyle='#e5e7eb';x.beginPath();\n" \
    " for(i=0;i<=4;i++){\n" \
    "  var gy=top+plotH*i/4;\n" \
    "  x.moveTo(left,gy+.5);x.lineTo(left+plotW,gy+.5);\n" \
    " }\n" \
    " x.stroke();\n" \
    " x.strokeStyle='#9ca3af';x.beginPath();\n" \
    " x.moveTo(left+.5,top);x.lineTo(left+.5,top+plotH);\n" \
    " x.lineTo(left+plotW,top+plotH);x.stroke();\n" \
    " x.fillStyle='#4b5563';x.font='11px system-ui,Arial';x.textAlign='right';\n" \
    " for(i=0;i<=4;i++){\n" \
    "  var vy=lo+(hi-lo)*(4-i)/4;\n" \
    "  var label=(valueType=='bytes')?fmtAxis(vy):Math.round(vy)+' kB';\n" \
    "  x.fillText(label,left-8,top+plotH*i/4+4);\n" \
    " }\n" \
    " drawAxisTitles(c,unit);\n" \
    " drawVerticalTimeLabels(c,times,left,top,plotW,plotH);\n" \
    " x.strokeStyle=color;x.lineWidth=2;x.beginPath();\n" \
    " for(i=0;i<values.length;i++){\n" \
    "  var px=left+i*plotW/(values.length-1);\n" \
    "  var py=top+plotH-(span==0?plotH/2:plotH*(values[i]-lo)/span);\n" \
    "  if(0==i){x.moveTo(px,py);}else{x.lineTo(px,py);}\n" \
    " }\n" \
    " x.stroke();\n" \
    " if(empty){empty.style.display=(values.length<2)?'flex':'none';}\n" \
    "}\n" \
    "function drawAxisTitles(c,unit){\n" \
    " var x=c.getContext('2d');\n" \
    " x.fillStyle='#374151';x.font='12px system-ui,Arial';\n" \
    " x.save();x.translate(20,c.height/2);x.rotate(-Math.PI / 2);\n" \
    " x.textAlign='center';x.fillText(unit,0,0);x.restore();\n" \
    " x.textAlign='center';x.fillText('时间',c.width/2,c.height-18);\n" \
    "}\n" \
    "function drawVerticalTimeLabels(c,times,left,top,plotW,plotH){\n" \
    " var x=c.getContext('2d');\n" \
    " var n=times.length,maxLabels=8,step=1,i,px;\n" \
    " if(n<2){return;}\n" \
    " maxLabels=Math.min(maxLabels,n);\n" \
    " step=Math.max(1,Math.ceil((n-1)/(maxLabels-1)));\n" \
    " x.fillStyle='#4b5563';x.font='10px system-ui,Arial';\n" \
    " for(i=0;i<n;i+=step){\n" \
    "  px=left+i*plotW/(n-1);\n" \
    "  x.save();x.translate(px+4,top+plotH+18);\n" \
    "  x.rotate(Math.PI / 2);x.textAlign='left';\n" \
    "  x.fillText(fmtFullClock(times[i]),0,0);x.restore();\n" \
    " }\n" \
    "}\n" \
    "function drawAllTrends(){\n" \
    " drawSingleTrend('trend-recent-leak',g_aLeak,g_aTimes,g_iInterval,'#4ea1ff','bytes','empty-trend-recent-leak');\n" \
    " drawSingleTrend('trend-recent-rss',g_aRss,g_aTimes,g_iInterval,'#3fbf7f','rss','empty-trend-recent-rss');\n" \
    " drawSingleTrend('trend-long-leak',g_aLongLeak,g_aLongTimes,g_iLongInterval,'#4ea1ff','bytes','empty-trend-long-leak');\n" \
    " drawSingleTrend('trend-long-rss',g_aLongRss,g_aLongTimes,g_iLongInterval,'#3fbf7f','rss','empty-trend-long-rss');\n" \
    "}\n" \
    "function bindSingleTrendHover(canvasId,hoverId,values,times,interval,valueType){\n" \
    " var c=document.getElementById(canvasId);\n" \
    " c.onmousemove=function(e){\n" \
    "  var n=values.length;if(n<2){return;}\n" \
    "  var r=c.getBoundingClientRect();\n" \
    "  var fx=((e.clientX-r.left)/r.width*c.width-74)/(c.width-96);\n" \
    "  var i=Math.round(fx*(n-1));\n" \
    "  if(i<0){i=0;} if(i>n-1){i=n-1;}\n" \
    "  var t=(times.length==n)?('@'+fmtClock(times[i])+' '):" \
    "('t=+'+(i*interval)+'s ');\n" \
    "  var v=(valueType=='bytes')?('未释放 '+fmtBytes(values[i])):" \
    "('rss '+Math.round(values[i])+' kB');\n" \
    "  document.getElementById(hoverId).textContent=t+v;\n" \
    " };\n" \
    " c.onmouseleave=function(){\n" \
    "  document.getElementById(hoverId).textContent='';\n" \
    " };\n" \
    "}\n" \
    "function bindAllTrendHover(){\n" \
    " bindSingleTrendHover('trend-recent-leak','hover-recent-leak',g_aLeak,g_aTimes,g_iInterval,'bytes');\n" \
    " bindSingleTrendHover('trend-recent-rss','hover-recent-rss',g_aRss,g_aTimes,g_iInterval,'rss');\n" \
    " bindSingleTrendHover('trend-long-leak','hover-long-leak',g_aLongLeak,g_aLongTimes,g_iLongInterval,'bytes');\n" \
    " bindSingleTrendHover('trend-long-rss','hover-long-rss',g_aLongRss,g_aLongTimes,g_iLongInterval,'rss');\n" \
    "}\n" \
    "function computeRate(sessionCount){\n" \
    " var n=g_aLeak.length,take=Math.min(7,n,sessionCount||0);\n" \
    " if(take<2||g_aTimes.length!==n){return null;}\n" \
    " for(var i=n-take+1;i<n;i++){\n" \
    "  if(!(g_aTimes[i]>g_aTimes[i-1])){return null;}\n" \
    " }\n" \
    " return (g_aLeak[n-1]-g_aLeak[n-take])*60/(g_aTimes[n-1]-g_aTimes[n-take]);\n" \
    "}\n" \
    "function renderBlocks(){\n" \
    " var i,rows=g_tBlocks.slice(),s='',f=g_sFilter.toLowerCase();\n" \
    " if(f){rows=rows.filter(function(b){\n" \
    "  return (b.func+' '+b.module+' '+(b.last_realloc_func||'')+' '+(b.last_realloc_module||'')+' '+(b.thread||'')+' '+(b.last_realloc_thread||'')).toLowerCase().indexOf(f)>=0;});}\n" \
    " if('size'==g_sSortCol){rows.sort(function(a,b){\n" \
    "  return g_bSortAsc?a.size-b.size:b.size-a.size;});}\n" \
    " else if('addr'==g_sSortCol){rows.sort(function(a,b){\n" \
    "  return g_bSortAsc?(a.ptr<b.ptr?-1:1):(a.ptr<b.ptr?1:-1);});}\n" \
    " for(i=0;i<rows.length;i++){\n" \
    "  var b=rows[i];\n" \
    "  var t=(b.time>0)?fmtFullClock(b.time):'-';\n" \
    "  var tr=(b.last_realloc_time>0)?fmtFullClock(b.last_realloc_time):'-';\n" \
    "  var lf=(b.last_realloc_func||'-');\n" \
    "  var th=(b.thread||'-')+' #'+(b.tid||0);\n" \
    "  var lth=(b.last_realloc_tid)?((b.last_realloc_thread||'-')+' #'+b.last_realloc_tid):'-';\n" \
    "  s+='<tr><td>'+b.ptr+'</td><td>'+t+'</td><td>'+fmtBytes(b.size)+'</td>" \
    "<td>'+esc(b.func)+'</td><td>'+esc(th)+'</td><td>'+tr+'</td>" \
    "<td>'+esc(lf)+'</td><td>'+esc(lth)+'</td>" \
    "<td>'+esc(b.module)+'</td></tr>';\n" \
    " }\n" \
    " document.querySelector('#tbl tbody').innerHTML=s;\n" \
    " var t=document.getElementById('trunc');\n" \
    " if(f){t.textContent='过滤显示 '+rows.length+' / '+g_tBlocks.length+' 块';}\n" \
    " else if(g_bTruncated){t.textContent='显示 '+g_iShown+' / '+g_iTotal+' 块';}\n" \
    " else{t.textContent='';}\n" \
    "}\n" \
    "function tick(){\n" \
    " fetch('/api/stats').then(function(r){return r.json();})" \
    ".then(function(d){\n" \
    "  document.getElementById('proc').textContent=d.proc;\n" \
    "  document.getElementById('target').textContent='监控进程: '+d.proc+'  (PID '+d.pid+')';\n" \
    "  document.getElementById('rss').textContent=d.vm_rss_kb+' kB';\n" \
    "  document.getElementById('vsize').textContent=d.vm_size_kb+' kB';\n" \
    "  document.getElementById('lbytes').textContent=fmtBytes(d.live_bytes);\n" \
    "  document.getElementById('lblocks').textContent=d.live_blocks;\n" \
    "  document.getElementById('untr').textContent=d.untracked;\n" \
    "  document.title='内存泄漏监控 - '+d.proc+' (PID '+d.pid+')';\n" \
    "  document.getElementById('lost').style.display='none';\n" \
    " }).catch(function(){\n" \
    "  document.getElementById('lost').style.display='inline';\n" \
    " });\n" \
    " fetch('/api/history').then(function(r){return r.json();})" \
    ".then(function(d){\n" \
    "  g_aLeak=d.leak;g_aRss=d.rss;\n" \
    "  if(d.times){g_aTimes=d.times;}\n" \
    "  if(d.interval){g_iInterval=d.interval;}\n" \
    "  if(d.recent_leak){g_aLeak=d.recent_leak;}\n" \
    "  if(d.recent_rss){g_aRss=d.recent_rss;}\n" \
    "  if(d.recent_times){g_aTimes=d.recent_times;}\n" \
    "  if(d.recent_interval){g_iInterval=d.recent_interval;}\n" \
    "  if(d.long_leak){g_aLongLeak=d.long_leak;}\n" \
    "  if(d.long_rss){g_aLongRss=d.long_rss;}\n" \
    "  if(d.long_times){g_aLongTimes=d.long_times;}\n" \
    "  if(d.long_interval){g_iLongInterval=d.long_interval;}\n" \
    "  drawAllTrends();\n" \
    "  bindAllTrendHover();\n" \
    "  var rt=computeRate(d.session_count);\n" \
    "  document.getElementById('rate').textContent=" \
    "(rt===null)?'-':fmtBytes(Math.round(rt))+'/min';\n" \
    " }).catch(function(){\n" \
    "  document.getElementById('lost').style.display='inline';\n" \
    " });\n" \
    "}\n" \
    "function loadBlocks(){\n" \
    " fetch('/api/blocks').then(function(r){return r.json();})" \
    ".then(function(d){\n" \
    "  g_tBlocks=d.blocks||[];\n" \
    "  g_bTruncated=!!d.truncated;g_iShown=d.shown||0;g_iTotal=d.total||0;\n" \
    "  renderBlocks();\n" \
    " }).catch(function(){\n" \
    "  document.getElementById('lost').style.display='inline';\n" \
    " });\n" \
    "}\n" \
    "document.getElementById('th-size').onclick=function(){\n" \
    " if('size'==g_sSortCol){g_bSortAsc=!g_bSortAsc;}\n" \
    " else{g_sSortCol='size';g_bSortAsc=false;}\n" \
    " renderBlocks();\n" \
    "};\n" \
    "document.getElementById('th-addr').onclick=function(){\n" \
    " if('addr'==g_sSortCol){g_bSortAsc=!g_bSortAsc;}\n" \
    " else{g_sSortCol='addr';g_bSortAsc=false;}\n" \
    " renderBlocks();\n" \
    "};\n" \
    "document.getElementById('flt').oninput=function(){\n" \
    " g_sFilter=this.value;renderBlocks();\n" \
    "};\n" \
    "bindAllTrendHover();\n" \
    "document.getElementById('btn-refresh').onclick=loadBlocks;\n" \
    "setInterval(tick,10000);\n" \
    "tick();\n" \
    "loadBlocks();\n" \
    "</script>\n" \
    "</body>\n" \
    "</html>\n"

/* Listener socket of the monitor thread, owned by the thread. */
static int g_iListenFd = -1;
//lijielong_BMC_20261222 +, the forked child reuses the inherited listener.
static int g_iListenInherited = 0;
/* Bind address and port, copied once before the thread starts. */
static char g_acBindAddr[MLEAK_WEB_ADDR_BUFFER] = "";
static unsigned int g_uiBindPort = 0;
/* Fork state, changed only in async-signal-safe fork handlers. */
static volatile sig_atomic_t g_iWebRestartPending = 0;
/* Stop flag used only while Web threads are being created. */
static volatile sig_atomic_t g_iWebStop = 0;
/* Thread handles while startup is in progress; cleared after detach. */
static pthread_t g_tSamplerThread;
static pthread_t g_tListenerThread;

/* Fixed client slots. A slow client owns one slot and cannot block the
   listener or other clients. The response buffer is static so the monitor
   never allocates tracked memory while serving requests. */
#define MLEAK_WEB_MAX_CLIENTS       8
#define MLEAK_WEB_OUT_BUFFER        32768

typedef enum MleakWebClientState
{
    MLEAK_WEB_CLIENT_FREE = 0,
    MLEAK_WEB_CLIENT_READING,
    MLEAK_WEB_CLIENT_WRITING
} MleakWebClientState;

typedef enum MleakWebResponse
{
    MLEAK_WEB_RESPONSE_NONE = 0,
    MLEAK_WEB_RESPONSE_STATIC,
    MLEAK_WEB_RESPONSE_BLOCKS,
    MLEAK_WEB_RESPONSE_HISTORY
} MleakWebResponse;

typedef struct MleakWebClient
{
    int iFd;
    int iState;
    long long llDeadlineMs;
    char acRequest[MLEAK_WEB_REQUEST_MAX + 1];
    size_t uiRequestLen;
    char acOut[MLEAK_WEB_OUT_BUFFER];
    size_t uiOutLen;
    size_t uiOutOff;
    int iResponse;
    int iOverflow;
    MleakBlockSnapshot tSnapshot;
    int iHasSnapshot;
    int iFull;
    size_t uiRowIndex;
    int iBlocksTailDone;
    int iHistoryPhase;
    size_t uiHistoryIndex;
    size_t uiSessionCount;
    size_t uiRecentCount;
    size_t uiLongCount;
    int iHistoryDone;
} MleakWebClient;

static MleakWebClient g_aWebClients[MLEAK_WEB_MAX_CLIENTS];

/* Two ring buffers of trend samples, written by the sampler thread and read
   by /api/history handlers, guarded by its own small lock. The recent buffer
   keeps 10-second samples, the long buffer keeps 1-minute samples. */
static pthread_mutex_t g_tHistLock = PTHREAD_MUTEX_INITIALIZER;
static int64_t g_alHistLeak[MLEAK_WEB_HIST_MAX];
static uint64_t g_alHistRss[MLEAK_WEB_HIST_MAX];
static time_t g_alHistTime[MLEAK_WEB_HIST_MAX]; /* Wall clock of each sample. */
//lijielong_BMC_20261224 +, exclude persisted and inherited samples from the growth rate.
static size_t g_uiSessionCount = 0;
static int g_iHistLen = 0;   /* Valid sample count, 0 .. MLEAK_WEB_HIST_MAX. */
static int g_iHistHead = 0;  /* Next write slot, advances modulo the max. */
static int64_t g_alHistLongLeak[MLEAK_WEB_LONG_HIST_MAX];
static uint64_t g_alHistLongRss[MLEAK_WEB_LONG_HIST_MAX];
static time_t g_alHistLongTime[MLEAK_WEB_LONG_HIST_MAX];
static int g_iHistLongLen = 0;
static int g_iHistLongHead = 0;
static int g_iSampleIntervalSec = MLEAK_WEB_SAMPLE_INTERVAL_SEC;
static int g_iLongIntervalSec = MLEAK_WEB_LONG_INTERVAL_SEC;
static char g_acHistoryPath[MLEAK_WEB_HISTORY_PATH_MAX];
static long long g_llLongBucket = 0;
static int64_t g_llPendingLeak = 0;
static uint64_t g_ullPendingRss = 0;
static time_t g_tPendingTime = 0;
static int g_iPendingValid = 0;

static long long mleak_web_now_ms(void)
{
    struct timespec tTime;
    if (0 != clock_gettime(CLOCK_MONOTONIC, &tTime))
    {
        return 0;
    }
    return ((long long)tTime.tv_sec * 1000LL) + (tTime.tv_nsec / 1000000LL);
}

static int mleak_web_deadline_expired(MleakWebClient *ptClient)
{
    return (NULL != ptClient) && (0 != ptClient->llDeadlineMs) &&
           (mleak_web_now_ms() >= ptClient->llDeadlineMs);
}

static int mleak_web_deadline_remaining_ms(MleakWebClient *ptClient)
{
    long long llNow = 0;
    long long llLeft = 0;

    if (NULL == ptClient)
    {
        return 0;
    }
    llNow = mleak_web_now_ms();
    llLeft = ptClient->llDeadlineMs - llNow;
    return (llLeft > 0) ? ((int)((llLeft > 1000) ? 1000 : llLeft)) : 0;
}

static void mleak_web_json_escape(const char *pcInput, char *pcOutput,
                                  size_t uiOutputLen)
{
    size_t uiIn = 0;
    size_t uiOut = 0;

    if ((NULL == pcOutput) || (0 == uiOutputLen))
    {
        return;
    }

    if (NULL == pcInput)
    {
        pcOutput[0] = '\0';
        return;
    }

    while ((pcInput[uiIn] != '\0') && (uiOut + 6 < uiOutputLen))
    {
        unsigned char ucChar = (unsigned char)pcInput[uiIn];
        switch (ucChar)
        {
            case '"':
                pcOutput[uiOut++] = '\\';
                pcOutput[uiOut++] = '"';
                break;
            case '\\':
                pcOutput[uiOut++] = '\\';
                pcOutput[uiOut++] = '\\';
                break;
            case '\b':
                pcOutput[uiOut++] = '\\';
                pcOutput[uiOut++] = 'b';
                break;
            case '\f':
                pcOutput[uiOut++] = '\\';
                pcOutput[uiOut++] = 'f';
                break;
            case '\n':
                pcOutput[uiOut++] = '\\';
                pcOutput[uiOut++] = 'n';
                break;
            case '\r':
                pcOutput[uiOut++] = '\\';
                pcOutput[uiOut++] = 'r';
                break;
            case '\t':
                pcOutput[uiOut++] = '\\';
                pcOutput[uiOut++] = 't';
                break;
            default:
                if (ucChar < 0x20)
                {
                    (void)snprintf(&pcOutput[uiOut], 7, "\\u%04x", ucChar);
                    uiOut += 6;
                }
                else
                {
                    pcOutput[uiOut++] = (char)ucChar;
                }
                break;
        }
        uiIn++;
    }
    pcOutput[uiOut] = '\0';
}

/******************************************************************************
 * Function    : mleak_web_send_all
 * Description : Write a complete buffer before the current request deadline.
 * Parameters  : iFd    [IN] Client socket.
 *               pcData [IN] Data to send.
 *               uiLen  [IN] Length of the data in bytes.
 * Return      : 0 on success, -1 when the client cannot keep up or fails.
 * Notes       : poll bounds slow clients; MSG_NOSIGNAL prevents process-wide
 *               SIGPIPE handling. EINTR is retried until the deadline.
 ******************************************************************************/
static void mleak_web_client_append(MleakWebClient *ptClient,
                                    const char *pcData, size_t uiLen)
{
    size_t uiRoom = 0;

    if ((NULL == ptClient) || (NULL == pcData) || (0 == uiLen))
    {
        return;
    }
    if (0 != ptClient->iOverflow)
    {
        return;
    }
    uiRoom = sizeof(ptClient->acOut) - ptClient->uiOutLen;
    if (uiLen > uiRoom)
    {
        ptClient->iOverflow = 1;
        return;
    }
    memcpy(ptClient->acOut + ptClient->uiOutLen, pcData, uiLen);
    ptClient->uiOutLen += uiLen;
    ptClient->acOut[ptClient->uiOutLen] = '\0';
}

static void mleak_web_client_reset(MleakWebClient *ptClient)
{
    if (NULL == ptClient)
    {
        return;
    }
    if (0 != ptClient->iHasSnapshot)
    {
        mleak_free_block_snapshot(&ptClient->tSnapshot);
        ptClient->iHasSnapshot = 0;
    }
    if (0 <= ptClient->iFd)
    {
        (void)close(ptClient->iFd);
    }
    memset(ptClient, 0, sizeof(*ptClient));
    ptClient->iFd = -1;
    ptClient->iState = MLEAK_WEB_CLIENT_FREE;
}

static void mleak_web_client_init(MleakWebClient *ptClient, int iFd)
{
    memset(ptClient, 0, sizeof(*ptClient));
    ptClient->iFd = iFd;
    ptClient->iState = MLEAK_WEB_CLIENT_READING;
    ptClient->llDeadlineMs = mleak_web_now_ms() + MLEAK_WEB_REQUEST_DEADLINE_MS;
}

static unsigned long long mleak_web_read_kb(const char *pcPath, const char *pcKey)
{
    char acBuffer[MLEAK_WEB_STATUS_BUFFER];
    const char *pcValue = NULL;
    char *pcEnd = NULL;
    long lValue = 0;
    ssize_t sGot = 0;
    int iFd = -1;

    iFd = open(pcPath, O_RDONLY);
    if (0 > iFd)
    {
        return 0;
    }
    sGot = read(iFd, acBuffer, sizeof(acBuffer) - 1);
    (void)close(iFd);
    if (0 >= sGot)
    {
        return 0;
    }
    acBuffer[sGot] = '\0';

    pcValue = strstr(acBuffer, pcKey);
    if (NULL == pcValue)
    {
        return 0;
    }
    pcValue += strlen(pcKey);
    while ((' ' == *pcValue) || ('\t' == *pcValue))
    {
        pcValue++;
    }

    lValue = strtol(pcValue, &pcEnd, 10);
    if ((pcEnd == pcValue) || (0L >= lValue))
    {
        return 0;
    }

    return (unsigned long long)lValue;
}

/******************************************************************************
 * Function    : mleak_web_sample_once
 * Description : Take one trend sample into the ring buffer.
 * Parameters  : None
 * Return      : None
 * Notes       : Reads the tracker numbers and VmRSS, appends under the
 *               history lock. The buffer keeps the newest
 *               MLEAK_WEB_HIST_MAX samples, older ones fall out.
 ******************************************************************************/
static int mleak_web_history_ring_index(int iLen, int iHead, size_t uiIndex)
{
    int iStart = 0;

    if ((NULL == g_alHistLeak) || ((int)uiIndex >= iLen))
    {
        return 0;
    }
    iStart = iHead - iLen;
    if (0 > iStart)
    {
        iStart += MLEAK_WEB_HIST_MAX;
    }
    return (iStart + (int)uiIndex) % MLEAK_WEB_HIST_MAX;
}

static int mleak_web_history_long_index(size_t uiIndex)
{
    int iStart = 0;

    if ((int)uiIndex >= g_iHistLongLen)
    {
        return 0;
    }
    iStart = g_iHistLongHead - g_iHistLongLen;
    if (0 > iStart)
    {
        iStart += MLEAK_WEB_LONG_HIST_MAX;
    }
    return (iStart + (int)uiIndex) % MLEAK_WEB_LONG_HIST_MAX;
}

static void mleak_web_history_push_long_locked(time_t tTime, int64_t llLeak,
                                               uint64_t ullRss)
{
    time_t tCutoff = tTime - MLEAK_WEB_LONG_WINDOW_SEC;

    //lijielong_BMC_20261224 M, eviction changes the length, not the next write slot.
    while ((0 < g_iHistLongLen) &&
           (g_alHistLongTime[mleak_web_history_long_index(0)] < tCutoff))
    {
        g_iHistLongLen--;
    }

    if (MLEAK_WEB_LONG_HIST_MAX <= g_iHistLongLen)
    {
        g_iHistLongLen--;
    }

    g_alHistLongLeak[g_iHistLongHead] = llLeak;
    g_alHistLongRss[g_iHistLongHead] = ullRss;
    g_alHistLongTime[g_iHistLongHead] = tTime;
    g_iHistLongHead = (g_iHistLongHead + 1) % MLEAK_WEB_LONG_HIST_MAX;
    g_iHistLongLen++;
}

static void mleak_web_history_read_env(unsigned int uiPort)
{
    const char *pcValue = NULL;
    char acPath[MLEAK_WEB_HISTORY_PATH_MAX];
    long lValue = 0;
    char *pcEnd = NULL;

    pcValue = getenv("MLEAK_WEB_SAMPLE_INTERVAL_SEC");
    if (NULL != pcValue)
    {
        errno = 0;
        lValue = strtol(pcValue, &pcEnd, 10);
        if ((0 == errno) && ('\0' != pcValue[0]) && ('\0' == pcEnd[0]) &&
            (0 < lValue) && (3600 >= lValue))
        {
            g_iSampleIntervalSec = (int)lValue;
        }
    }

    pcValue = getenv("MLEAK_WEB_LONG_INTERVAL_SEC");
    if (NULL != pcValue)
    {
        errno = 0;
        lValue = strtol(pcValue, &pcEnd, 10);
        if ((0 == errno) && ('\0' != pcValue[0]) && ('\0' == pcEnd[0]) &&
            (0 < lValue) && (86400 >= lValue))
        {
            g_iLongIntervalSec = (int)lValue;
        }
    }

    pcValue = getenv("MLEAK_HISTORY_FILE");
    if ((NULL != pcValue) && ('\0' != pcValue[0]))
    {
        (void)snprintf(g_acHistoryPath, sizeof(g_acHistoryPath), "%s", pcValue);
    }
    else
    {
        (void)mkdir(MLEAK_WEB_HISTORY_DEFAULT_DIR, 0755);
        (void)snprintf(acPath, sizeof(acPath), "%s/history_%u.json",
                       MLEAK_WEB_HISTORY_DEFAULT_DIR, uiPort);
        (void)snprintf(g_acHistoryPath, sizeof(g_acHistoryPath), "%s", acPath);
    }
}

static int mleak_web_history_load(void)
{
    FILE *pFile = NULL;
    int iVersion = 0;
    int iRecentInterval = 0;
    int iLongInterval = 0;
    int iIndex = 0;
    int iChar = 0;
    long long llTime = 0;
    long long llLeak = 0;
    unsigned long long ullRss = 0;
    time_t tNow = time(NULL);
    time_t tCutoff = tNow - MLEAK_WEB_LONG_WINDOW_SEC;

    pFile = fopen(g_acHistoryPath, "r");
    if (NULL == pFile)
    {
        return -1;
    }

    if (2 != fscanf(pFile, "{\"version\":%d,\"recent_interval\":%d,\"recent\":[",
                    &iVersion, &iRecentInterval))
    {
        (void)fclose(pFile);
        return -1;
    }
    if (MLEAK_WEB_HISTORY_VERSION != iVersion)
    {
        (void)fclose(pFile);
        return -1;
    }

    (void)pthread_mutex_lock(&g_tHistLock);
    memset(g_alHistLeak, 0, sizeof(g_alHistLeak));
    memset(g_alHistRss, 0, sizeof(g_alHistRss));
    memset(g_alHistTime, 0, sizeof(g_alHistTime));
    memset(g_alHistLongLeak, 0, sizeof(g_alHistLongLeak));
    memset(g_alHistLongRss, 0, sizeof(g_alHistLongRss));
    memset(g_alHistLongTime, 0, sizeof(g_alHistLongTime));
    g_uiSessionCount = 0;
    g_iHistLen = 0;
    g_iHistHead = 0;
    g_iHistLongLen = 0;
    g_iHistLongHead = 0;
    g_iPendingValid = 0;

    for (iIndex = 0; MLEAK_WEB_HIST_MAX > iIndex; iIndex++)
    {
        do
        {
            iChar = fgetc(pFile);
        } while ((' ' == iChar) || ('\n' == iChar) || ('\r' == iChar) ||
                 ('\t' == iChar) || (',' == iChar));
        if (']' == iChar)
        {
            break;
        }
        if ('[' != iChar)
        {
            (void)pthread_mutex_unlock(&g_tHistLock);
            (void)fclose(pFile);
            return -1;
        }
        if (3 != fscanf(pFile, "%lld,%lld,%llu]", &llTime, &llLeak, &ullRss))
        {
            (void)pthread_mutex_unlock(&g_tHistLock);
            (void)fclose(pFile);
            return -1;
        }
        g_alHistLeak[g_iHistHead] = (int64_t)llLeak;
        g_alHistRss[g_iHistHead] = (uint64_t)ullRss;
        g_alHistTime[g_iHistHead] = (time_t)llTime;
        g_iHistHead = (g_iHistHead + 1) % MLEAK_WEB_HIST_MAX;
        g_iHistLen++;
    }

    //lijielong_BMC_20261224 M, a full ring exits the loop before the closing bracket.
    if ((MLEAK_WEB_HIST_MAX == g_iHistLen) && (']' != fgetc(pFile)))
    {
        (void)pthread_mutex_unlock(&g_tHistLock);
        (void)fclose(pFile);
        return -1;
    }

    if (1 != fscanf(pFile, ",\"long_interval\":%d,\"long\":[", &iLongInterval))
    {
        (void)pthread_mutex_unlock(&g_tHistLock);
        (void)fclose(pFile);
        return -1;
    }

    for (iIndex = 0; MLEAK_WEB_LONG_HIST_MAX > iIndex; iIndex++)
    {
        do
        {
            iChar = fgetc(pFile);
        } while ((' ' == iChar) || ('\n' == iChar) || ('\r' == iChar) ||
                 ('\t' == iChar) || (',' == iChar));
        if (']' == iChar)
        {
            break;
        }
        if ('[' != iChar)
        {
            (void)pthread_mutex_unlock(&g_tHistLock);
            (void)fclose(pFile);
            return -1;
        }
        if (3 != fscanf(pFile, "%lld,%lld,%llu]", &llTime, &llLeak, &ullRss))
        {
            (void)pthread_mutex_unlock(&g_tHistLock);
            (void)fclose(pFile);
            return -1;
        }
        if ((time_t)llTime >= tCutoff)
        {
            mleak_web_history_push_long_locked((time_t)llTime, (int64_t)llLeak,
                                               (uint64_t)ullRss);
        }
    }

    //lijielong_BMC_20261224 M, persisted long samples are already complete.
    //The first new sample starts a fresh pending bucket.
    (void)pthread_mutex_unlock(&g_tHistLock);
    (void)fclose(pFile);
    return 0;
}

static void mleak_web_history_save(void)
{
    FILE *pTmp = NULL;
    char acTmp[MLEAK_WEB_HISTORY_PATH_MAX + 32];
    int iIndex = 0;
    int iSlot = 0;
    int iFailed = 0;

    //lijielong_BMC_20261224 M, parent and child must not truncate each other's staging file.
    memset(acTmp, 0, sizeof(acTmp));
    (void)snprintf(acTmp, sizeof(acTmp), "%s.%ld.tmp", g_acHistoryPath, (long)getpid());
    pTmp = fopen(acTmp, "w");
    if (NULL == pTmp)
    {
        return;
    }

    (void)fprintf(pTmp, "{\"version\":%d,\"recent_interval\":%d,\"recent\":[",
                  MLEAK_WEB_HISTORY_VERSION, g_iSampleIntervalSec);
    (void)pthread_mutex_lock(&g_tHistLock);
    for (iIndex = 0; iIndex < g_iHistLen; iIndex++)
    {
        iSlot = mleak_web_history_ring_index(g_iHistLen, g_iHistHead,
                                             (size_t)iIndex);
        (void)fprintf(pTmp, "%s[%lld,%lld,%llu]", (0 == iIndex) ? "" : ",",
                      (long long)g_alHistTime[iSlot],
                      (long long)g_alHistLeak[iSlot],
                      (unsigned long long)g_alHistRss[iSlot]);
    }
    (void)fprintf(pTmp, "],\"long_interval\":%d,\"long\":[", g_iLongIntervalSec);
    for (iIndex = 0; iIndex < g_iHistLongLen; iIndex++)
    {
        iSlot = mleak_web_history_long_index((size_t)iIndex);
        (void)fprintf(pTmp, "%s[%lld,%lld,%llu]", (0 == iIndex) ? "" : ",",
                      (long long)g_alHistLongTime[iSlot],
                      (long long)g_alHistLongLeak[iSlot],
                      (unsigned long long)g_alHistLongRss[iSlot]);
    }
    (void)pthread_mutex_unlock(&g_tHistLock);
    (void)fprintf(pTmp, "]}\n");
    //lijielong_BMC_20261224 M, publish only after all buffered output succeeds.
    iFailed = ferror(pTmp);
    if (0 != fflush(pTmp))
    {
        iFailed = 1;
    }
    if ((0 != fclose(pTmp)) || (0 != iFailed))
    {
        return;
    }
    if (0 != rename(acTmp, g_acHistoryPath))
    {
        return;
    }
}

static void mleak_web_sample_once(void)
{
    size_t uiLiveBlocks = 0;
    size_t uiLiveBytes = 0;
    size_t uiUntracked = 0;
    unsigned long long ullRssKb = 0;
    time_t tNow = time(NULL);
    long long llBucket = 0;
    int iNeedSave = 0;

    (void)mleak_get_stats(&uiLiveBlocks, &uiLiveBytes, &uiUntracked);
    ullRssKb = mleak_web_read_kb("/proc/self/status", "VmRSS:");
    llBucket = (long long)(tNow / g_iLongIntervalSec);

    (void)pthread_mutex_lock(&g_tHistLock);
    if (MLEAK_WEB_HIST_MAX > g_uiSessionCount)
    {
        g_uiSessionCount++;
    }
    g_alHistLeak[g_iHistHead] = (int64_t)uiLiveBytes;
    g_alHistRss[g_iHistHead] = (uint64_t)ullRssKb;
    g_alHistTime[g_iHistHead] = tNow;
    g_iHistHead = (g_iHistHead + 1) % MLEAK_WEB_HIST_MAX;
    if (g_iHistLen < MLEAK_WEB_HIST_MAX)
    {
        g_iHistLen++;
    }

    if (0 == g_iPendingValid)
    {
        g_llLongBucket = llBucket;
        g_llPendingLeak = (int64_t)uiLiveBytes;
        g_ullPendingRss = (uint64_t)ullRssKb;
        g_tPendingTime = tNow;
        g_iPendingValid = 1;
    }
    else if (llBucket != g_llLongBucket)
    {
        mleak_web_history_push_long_locked(g_tPendingTime, g_llPendingLeak,
                                           g_ullPendingRss);
        g_llLongBucket = llBucket;
        g_llPendingLeak = (int64_t)uiLiveBytes;
        g_ullPendingRss = (uint64_t)ullRssKb;
        g_tPendingTime = tNow;
        iNeedSave = 1;
    }
    else
    {
        g_llPendingLeak = (int64_t)uiLiveBytes;
        g_ullPendingRss = (uint64_t)ullRssKb;
        g_tPendingTime = tNow;
    }
    (void)pthread_mutex_unlock(&g_tHistLock);

    if (0 != iNeedSave)
    {
        mleak_web_history_save();
    }
}

static void *mleak_web_sampler_thread(void *pArg)
{
    (void)pArg;
    mleak_set_thread_untracked(1);

    while (0 == g_iWebStop)
    {
        mleak_web_sample_once();
        sleep(g_iSampleIntervalSec);
    }

    return NULL;
}

static void mleak_web_history_append_array(MleakWebClient *ptClient, int iKind)
{
    int64_t alLeak[MLEAK_WEB_HISTORY_CHUNK_ROWS];
    uint64_t alRss[MLEAK_WEB_HISTORY_CHUNK_ROWS];
    time_t alTime[MLEAK_WEB_HISTORY_CHUNK_ROWS];
    size_t uiChunk = 0;
    size_t uiCount = 0;
    size_t uiIndex = 0;
    char acNum[64];
    int iLength = 0;

    memset(alLeak, 0, sizeof(alLeak));
    memset(alRss, 0, sizeof(alRss));
    memset(alTime, 0, sizeof(alTime));

    (void)pthread_mutex_lock(&g_tHistLock);
    if ((0 == iKind) || (1 == iKind) || (2 == iKind))
    {
        uiCount = ptClient->uiRecentCount;
    }
    else
    {
        uiCount = ptClient->uiLongCount;
    }

    while ((MLEAK_WEB_HISTORY_CHUNK_ROWS > uiChunk) &&
           (ptClient->uiHistoryIndex < uiCount))
    {
        uiIndex = ptClient->uiHistoryIndex;
        if ((0 == iKind) || (1 == iKind) || (2 == iKind))
        {
            iLength = mleak_web_history_ring_index((int)uiCount, g_iHistHead,
                                                   uiIndex);
            alLeak[uiChunk] = g_alHistLeak[iLength];
            alRss[uiChunk] = g_alHistRss[iLength];
            alTime[uiChunk] = g_alHistTime[iLength];
        }
        else
        {
            iLength = mleak_web_history_long_index(uiIndex);
            alLeak[uiChunk] = g_alHistLongLeak[iLength];
            alRss[uiChunk] = g_alHistLongRss[iLength];
            alTime[uiChunk] = g_alHistLongTime[iLength];
        }
        uiChunk++;
        ptClient->uiHistoryIndex++;
    }
    (void)pthread_mutex_unlock(&g_tHistLock);

    for (uiIndex = 0; uiChunk > uiIndex; uiIndex++)
    {
        if (0 == iKind)
        {
            iLength = snprintf(acNum, sizeof(acNum), "%s%lld",
                               (0 == uiIndex) ? "" : ",",
                               (long long)alLeak[uiIndex]);
        }
        else if (1 == iKind)
        {
            iLength = snprintf(acNum, sizeof(acNum), "%s%llu",
                               (0 == uiIndex) ? "" : ",",
                               (unsigned long long)alRss[uiIndex]);
        }
        else if (2 == iKind)
        {
            iLength = snprintf(acNum, sizeof(acNum), "%s%lld",
                               (0 == uiIndex) ? "" : ",",
                               (long long)alTime[uiIndex]);
        }
        else if (3 == iKind)
        {
            iLength = snprintf(acNum, sizeof(acNum), "%s%lld",
                               (0 == uiIndex) ? "" : ",",
                               (long long)alLeak[uiIndex]);
        }
        else if (4 == iKind)
        {
            iLength = snprintf(acNum, sizeof(acNum), "%s%llu",
                               (0 == uiIndex) ? "" : ",",
                               (unsigned long long)alRss[uiIndex]);
        }
        else
        {
            iLength = snprintf(acNum, sizeof(acNum), "%s%lld",
                               (0 == uiIndex) ? "" : ",",
                               (long long)alTime[uiIndex]);
        }
        if (0 < iLength)
        {
            mleak_web_client_append(ptClient, acNum, (size_t)iLength);
        }
    }

    /* A full chunk is not the end of the array. Emit the separator that the
       next chunk will otherwise suppress because its first row is local index
       zero. Otherwise two adjacent numeric samples join into one huge value. */
    if ((MLEAK_WEB_HISTORY_CHUNK_ROWS == uiChunk) &&
        (ptClient->uiHistoryIndex < uiCount))
    {
        mleak_web_client_append(ptClient, ",", 1);
    }

    if (ptClient->uiHistoryIndex >= uiCount)
    {
        ptClient->iHistoryPhase++;
        ptClient->uiHistoryIndex = 0;
    }
}

static void mleak_web_history_append_chunk(MleakWebClient *ptClient)
{
    char acNum[256];
    int iLength = 0;

    switch (ptClient->iHistoryPhase)
    {
        case 0:
            iLength = snprintf(acNum, sizeof(acNum),
                               "{\"interval\":%d,\"count\":%u,\"leak\":[",
                               g_iSampleIntervalSec,
                               (unsigned int)ptClient->uiRecentCount);
            if (0 < iLength)
            {
                mleak_web_client_append(ptClient, acNum, (size_t)iLength);
            }
            ptClient->iHistoryPhase = 1;
            break;
        case 1:
            mleak_web_history_append_array(ptClient, 0);
            break;
        case 2:
            mleak_web_client_append(ptClient, "],\"rss\":[",
                                    sizeof("],\"rss\":[") - 1);
            ptClient->iHistoryPhase = 3;
            break;
        case 3:
            mleak_web_history_append_array(ptClient, 1);
            break;
        case 4:
            mleak_web_client_append(ptClient, "],\"times\":[",
                                    sizeof("],\"times\":[") - 1);
            ptClient->iHistoryPhase = 5;
            break;
        case 5:
            mleak_web_history_append_array(ptClient, 2);
            break;
        case 6:
            iLength = snprintf(acNum, sizeof(acNum),
                               "],\"session_count\":%zu,\"recent_interval\":%d,\"recent_count\":%u,"
                               "\"recent_leak\":[",
                               ptClient->uiSessionCount,
                               g_iSampleIntervalSec,
                               (unsigned int)ptClient->uiRecentCount);
            if (0 < iLength)
            {
                mleak_web_client_append(ptClient, acNum, (size_t)iLength);
            }
            ptClient->iHistoryPhase = 7;
            break;
        case 7:
            mleak_web_history_append_array(ptClient, 0);
            break;
        case 8:
            mleak_web_client_append(ptClient, "],\"recent_rss\":[",
                                    sizeof("],\"recent_rss\":[") - 1);
            ptClient->iHistoryPhase = 9;
            break;
        case 9:
            mleak_web_history_append_array(ptClient, 1);
            break;
        case 10:
            mleak_web_client_append(ptClient, "],\"recent_times\":[",
                                    sizeof("],\"recent_times\":[") - 1);
            ptClient->iHistoryPhase = 11;
            break;
        case 11:
            mleak_web_history_append_array(ptClient, 2);
            break;
        case 12:
            iLength = snprintf(acNum, sizeof(acNum),
                               "],\"long_interval\":%d,\"long_count\":%u,"
                               "\"long_leak\":[",
                               g_iLongIntervalSec,
                               (unsigned int)ptClient->uiLongCount);
            if (0 < iLength)
            {
                mleak_web_client_append(ptClient, acNum, (size_t)iLength);
            }
            ptClient->iHistoryPhase = 13;
            break;
        case 13:
            mleak_web_history_append_array(ptClient, 3);
            break;
        case 14:
            mleak_web_client_append(ptClient, "],\"long_rss\":[",
                                    sizeof("],\"long_rss\":[") - 1);
            ptClient->iHistoryPhase = 15;
            break;
        case 15:
            mleak_web_history_append_array(ptClient, 4);
            break;
        case 16:
            mleak_web_client_append(ptClient, "],\"long_times\":[",
                                    sizeof("],\"long_times\":[") - 1);
            ptClient->iHistoryPhase = 17;
            break;
        case 17:
            mleak_web_history_append_array(ptClient, 5);
            break;
        case 18:
            mleak_web_client_append(ptClient, "]}", sizeof("]}") - 1);
            ptClient->iHistoryPhase = 19;
            ptClient->iHistoryDone = 1;
            break;
        default:
            ptClient->iHistoryDone = 1;
            break;
    }
}

static void mleak_web_prepare_history(MleakWebClient *ptClient)
{
    mleak_web_client_append(ptClient, MLEAK_WEB_JSON_HEAD,
                            sizeof(MLEAK_WEB_JSON_HEAD) - 1);
    (void)pthread_mutex_lock(&g_tHistLock);
    ptClient->uiSessionCount = g_uiSessionCount;
    ptClient->uiRecentCount = (size_t)g_iHistLen;
    ptClient->uiLongCount = (size_t)g_iHistLongLen;
    (void)pthread_mutex_unlock(&g_tHistLock);
    ptClient->iResponse = MLEAK_WEB_RESPONSE_HISTORY;
    ptClient->iHistoryPhase = 0;
    ptClient->uiHistoryIndex = 0;
    ptClient->iHistoryDone = 0;
    ptClient->uiOutOff = 0;
    mleak_web_history_append_chunk(ptClient);
}

//lijielong_BMC_P0_20261226 +, reject expensive requests on busy or low-memory hosts.
#define MLEAK_FULL_MIN_KB 65536ULL
#define MLEAK_FULL_INTERVAL_MS 60000LL
#define MLEAK_FULL_TIMEOUT_MS 60000LL
#define MLEAK_FULL_BATCH 64U
static long long g_llNextFullMs = 0;
static long long g_llSessionMs = 0;

static int mleak_web_cpu_ticks(unsigned long long *pullTotal, unsigned long long *pullIdle)
{
    unsigned long long a[8] = {0};
    FILE *pFile = fopen("/proc/stat", "r");
    int iFields = 0;
    if (NULL == pFile)
    {
        return -1;
    }
    iFields = fscanf(pFile, "cpu %llu %llu %llu %llu %llu %llu %llu %llu",
                     &a[0], &a[1], &a[2], &a[3], &a[4], &a[5], &a[6], &a[7]);
    (void)fclose(pFile);
    if (iFields < 4)
    {
        return -1;
    }
    *pullTotal = a[0] + a[1] + a[2] + a[3] + a[4] + a[5] + a[6] + a[7];
    *pullIdle = a[3];
    return 0;
}

static const char *mleak_web_full_guard(void)
{
    long long llNow = mleak_web_now_ms();
    unsigned long long ullFirst = 0, ullIdle = 0, ullLast = 0, ullFree = 0;
    if ((llNow <= 0) || (llNow < g_llNextFullMs))
    {
        return "cooldown";
    }
    g_llNextFullMs = llNow + MLEAK_FULL_INTERVAL_MS;
    if (mleak_web_read_kb("/proc/meminfo", "MemAvailable:") < MLEAK_FULL_MIN_KB)
    {
        return "memory";
    }
    if (0 != mleak_web_cpu_ticks(&ullFirst, &ullIdle))
    {
        return "cpu";
    }
    (void)usleep(120000);
    if ((0 != mleak_web_cpu_ticks(&ullLast, &ullFree)) ||
        (ullLast <= ullFirst) || (ullFree < ullIdle) ||
        ((ullFree - ullIdle) * 100ULL <= (ullLast - ullFirst) * 15ULL))
    {
        return "cpu";
    }
    return NULL;
}

static void mleak_web_prepare_stats(MleakWebClient *ptClient)
{
    char acBody[MLEAK_WEB_SEND_BUFFER];
    char acPath[256];
    char acName[256];
    char acNameJson[512];
    char *pcBase = NULL;
    ssize_t sNameLen = 0;
    unsigned long long ullRssKb = 0;
    unsigned long long ullVmSizeKb = 0;
    size_t uiLiveBlocks = 0;
    size_t uiLiveBytes = 0;
    size_t uiUntracked = 0;
    int iLength = 0;

    ullRssKb = mleak_web_read_kb("/proc/self/status", "VmRSS:");
    ullVmSizeKb = mleak_web_read_kb("/proc/self/status", "VmSize:");
    (void)mleak_get_stats(&uiLiveBlocks, &uiLiveBytes, &uiUntracked);

    acName[0] = '\0';
    sNameLen = readlink("/proc/self/exe", acPath, sizeof(acPath) - 1);
    if (sNameLen > 0)
    {
        acPath[sNameLen] = '\0';
        pcBase = strrchr(acPath, '/');
        pcBase = (NULL != pcBase) ? (pcBase + 1) : acPath;
        (void)snprintf(acName, sizeof(acName), "%s", pcBase);
    }
    mleak_web_json_escape(acName, acNameJson, sizeof(acNameJson));

    iLength = snprintf(acBody, sizeof(acBody),
                       "{\"pid\":%d,\"proc\":\"%s\",\"vm_rss_kb\":%llu,\"vm_size_kb\":%llu,"
                       "\"live_blocks\":%llu,\"live_bytes\":%llu,\"untracked\":%llu,\"full_limit\":%u,\"session_ms\":%lld}",
                       (int)getpid(), acNameJson, ullRssKb, ullVmSizeKb,
                       (unsigned long long)uiLiveBlocks,
                       (unsigned long long)uiLiveBytes,
                       (unsigned long long)uiUntracked, MLEAK_FULL_LIMIT, g_llSessionMs);
    if ((0 >= iLength) || ((size_t)iLength >= sizeof(acBody)))
    {
        return;
    }
    mleak_web_client_append(ptClient, MLEAK_WEB_JSON_HEAD,
                            sizeof(MLEAK_WEB_JSON_HEAD) - 1);
    mleak_web_client_append(ptClient, acBody, (size_t)iLength);
    ptClient->iResponse = MLEAK_WEB_RESPONSE_STATIC;
}

static void mleak_web_append_block_row(MleakWebClient *ptClient)
{
    const MleakBlockInfo *ptInfo = NULL;
    char acRow[MLEAK_WEB_ROW_BUFFER];
    char acOriginalSymbol[MLEAK_WEB_NAME_MAX];
    char acOriginalModule[MLEAK_WEB_NAME_MAX];
    char acOriginalFunc[MLEAK_WEB_ESCAPED_MAX + 32];
    char acLastSymbol[MLEAK_WEB_NAME_MAX];
    char acLastModule[MLEAK_WEB_NAME_MAX];
    char acLastFunc[MLEAK_WEB_ESCAPED_MAX + 32];
    char acOriginalFuncJson[MLEAK_WEB_ESCAPED_MAX + 48];
    char acOriginalModuleJson[MLEAK_WEB_ESCAPED_MAX];
    char acOriginalThreadJson[MLEAK_WEB_ESCAPED_MAX];
    char acLastFuncJson[MLEAK_WEB_ESCAPED_MAX + 48];
    char acLastModuleJson[MLEAK_WEB_ESCAPED_MAX];
    char acLastThreadJson[MLEAK_WEB_ESCAPED_MAX];
    size_t uiOriginalOffset = 0;
    size_t uiLastOffset = 0;
    int iLength = 0;

    if (0 == ptClient->iHasSnapshot)
    {
        return;
    }
    if (ptClient->uiRowIndex >= ptClient->tSnapshot.uiShownRows)
    {
        if (0 == ptClient->iBlocksTailDone)
        {
            mleak_web_client_append(ptClient, "]}", sizeof("]}") - 1);
            ptClient->iBlocksTailDone = 1;
        }
        return;
    }

    ptInfo = &ptClient->tSnapshot.ptInfos[ptClient->uiRowIndex];
    mleak_get_symbol(ptInfo->pCallerAddr, acOriginalSymbol, sizeof(acOriginalSymbol),
                     acOriginalModule, sizeof(acOriginalModule), &uiOriginalOffset);
    if (0 != uiOriginalOffset)
    {
        (void)snprintf(acOriginalFunc, sizeof(acOriginalFunc), "%s+0x%zx",
                       acOriginalSymbol, uiOriginalOffset);
    }
    else
    {
        (void)snprintf(acOriginalFunc, sizeof(acOriginalFunc), "%s", acOriginalSymbol);
    }
    mleak_web_json_escape(acOriginalFunc, acOriginalFuncJson, sizeof(acOriginalFuncJson));
    mleak_web_json_escape(acOriginalModule, acOriginalModuleJson, sizeof(acOriginalModuleJson));
    mleak_web_json_escape(ptInfo->acThread, acOriginalThreadJson,
                          sizeof(acOriginalThreadJson));

    acLastSymbol[0] = '\0';
    acLastModule[0] = '\0';
    acLastFunc[0] = '\0';
    acLastFuncJson[0] = '\0';
    acLastModuleJson[0] = '\0';
    if ((NULL != ptInfo->pLastReallocAddr) &&
        (ptInfo->pLastReallocAddr == ptInfo->pCallerAddr))
    {
        (void)snprintf(acLastFuncJson, sizeof(acLastFuncJson), "%s",
                       acOriginalFuncJson);
        (void)snprintf(acLastModuleJson, sizeof(acLastModuleJson), "%s",
                       acOriginalModuleJson);
    }
    else if (NULL != ptInfo->pLastReallocAddr)
    {
        mleak_get_symbol(ptInfo->pLastReallocAddr, acLastSymbol, sizeof(acLastSymbol),
                         acLastModule, sizeof(acLastModule), &uiLastOffset);
        if (0 != uiLastOffset)
        {
            (void)snprintf(acLastFunc, sizeof(acLastFunc), "%s+0x%zx",
                           acLastSymbol, uiLastOffset);
        }
        else
        {
            (void)snprintf(acLastFunc, sizeof(acLastFunc), "%s", acLastSymbol);
        }
        mleak_web_json_escape(acLastFunc, acLastFuncJson, sizeof(acLastFuncJson));
        mleak_web_json_escape(acLastModule, acLastModuleJson, sizeof(acLastModuleJson));
    }
    mleak_web_json_escape(ptInfo->acLastReallocThread, acLastThreadJson,
                          sizeof(acLastThreadJson));

    iLength = snprintf(acRow, sizeof(acRow),
                       "%s{\"ptr\":\"0x%llx\",\"size\":%llu,"
                       "\"caller\":\"0x%llx\",\"func\":\"%s\",\"module\":\"%s\","
                       "\"time\":%lld,"
                       "\"last_realloc_caller\":\"0x%llx\","
                       "\"last_realloc_func\":\"%s\","
                       "\"last_realloc_module\":\"%s\","
                       "\"last_realloc_time\":%lld,"
                       "\"realloc_count\":%u,"
                       "\"tid\":%ld,\"thread\":\"%s\","
                       "\"last_realloc_tid\":%ld,"
                       "\"last_realloc_thread\":\"%s\"}",
                       (0 == ptClient->uiRowIndex) ? "" : ",",
                       (unsigned long long)(uintptr_t)ptInfo->pUserPtr,
                       (unsigned long long)ptInfo->uiUserSize,
                       (unsigned long long)(uintptr_t)ptInfo->pCallerAddr,
                       acOriginalFuncJson, acOriginalModuleJson,
                       (long long)ptInfo->tAllocTime,
                       (NULL == ptInfo->pLastReallocAddr)
                           ? 0ULL
                           : (unsigned long long)(uintptr_t)ptInfo->pLastReallocAddr,
                       (NULL == ptInfo->pLastReallocAddr) ? "" : acLastFuncJson,
                       (NULL == ptInfo->pLastReallocAddr) ? "" : acLastModuleJson,
                       (long long)ptInfo->tLastReallocTime,
                       ptInfo->uiReallocCount,
                       ptInfo->lTid, acOriginalThreadJson,
                       ptInfo->lLastReallocTid, acLastThreadJson);
    if ((0 < iLength) && ((size_t)iLength < sizeof(acRow)))
    {
        mleak_web_client_append(ptClient, acRow, (size_t)iLength);
    }
    ptClient->uiRowIndex++;
}

static void mleak_web_prepare_blocks(MleakWebClient *ptClient, int iFull)
{
    char acHead[MLEAK_WEB_ROW_BUFFER];
    int iLength = 0;

    const char *pcError = NULL;
    mleak_web_client_append(ptClient, MLEAK_WEB_JSON_HEAD,
                            sizeof(MLEAK_WEB_JSON_HEAD) - 1);
    if (iFull)
    {
        pcError = mleak_web_full_guard();
        if ((NULL == pcError) && (0 != mleak_try_full_snapshot(&ptClient->tSnapshot)))
        {
            pcError = "budget";
        }
        ptClient->iFull = 1;
        ptClient->llDeadlineMs = mleak_web_now_ms() + MLEAK_FULL_TIMEOUT_MS;
    }
    else if (0 != mleak_snapshot_live_blocks(MLEAK_WEB_MAX_ROWS, &ptClient->tSnapshot))
    {
        pcError = "budget";
    }
    if (NULL != pcError)
    {
        iLength = snprintf(acHead, sizeof(acHead), "{\"error\":\"%s\"}", pcError);
        mleak_web_client_append(ptClient, acHead, (size_t)iLength);
        ptClient->iResponse = MLEAK_WEB_RESPONSE_STATIC;
        return;
    }

    ptClient->iHasSnapshot = 1;
    iLength = snprintf(acHead, sizeof(acHead),
                       "{\"total\":%llu,\"shown\":%llu,\"truncated\":%d,\"blocks\":[",
                       (unsigned long long)ptClient->tSnapshot.uiTotalRows,
                       (unsigned long long)ptClient->tSnapshot.uiShownRows,
                       ptClient->tSnapshot.iTruncated);
    if ((0 >= iLength) || ((size_t)iLength >= sizeof(acHead)))
    {
        return;
    }
    mleak_web_client_append(ptClient, acHead, (size_t)iLength);
    ptClient->iResponse = MLEAK_WEB_RESPONSE_BLOCKS;
    mleak_web_append_block_row(ptClient);
}

static void mleak_web_prepare_page(MleakWebClient *ptClient)
{
    mleak_web_client_append(ptClient, MLEAK_WEB_HTML_HEAD,
                            sizeof(MLEAK_WEB_HTML_HEAD) - 1);
    mleak_web_client_append(ptClient, MLEAK_WEB_INDEX_HTML,
                            sizeof(MLEAK_WEB_INDEX_HTML) - 1);
    ptClient->iResponse = MLEAK_WEB_RESPONSE_STATIC;
}

static void mleak_web_prepare_not_found(MleakWebClient *ptClient)
{
    mleak_web_client_append(ptClient, MLEAK_WEB_NOT_FOUND,
                            sizeof(MLEAK_WEB_NOT_FOUND) - 1);
    ptClient->iResponse = MLEAK_WEB_RESPONSE_STATIC;
}

static void mleak_web_prepare_method_error(MleakWebClient *ptClient)
{
    static const char s_acMethodError[] =
        "HTTP/1.0 405 Method Not Allowed\r\n"
        "Allow: GET\r\nContent-Type: text/plain\r\n"
        "Connection: close\r\n\r\nmethod not allowed\n";
    mleak_web_client_append(ptClient, s_acMethodError, sizeof(s_acMethodError) - 1);
    ptClient->iResponse = MLEAK_WEB_RESPONSE_STATIC;
}

static void mleak_web_prepare_request(MleakWebClient *ptClient)
{
    char acMethod[MLEAK_WEB_METHOD_MAX];
    char acPath[MLEAK_WEB_PATH_MAX];
    char *pcQuery = NULL;
    char *pcFragment = NULL;

    acMethod[0] = '\0';
    acPath[0] = '\0';
    (void)sscanf(ptClient->acRequest, "%7s %255s", acMethod, acPath);

    pcQuery = strchr(acPath, '?');
    if (NULL != pcQuery)
    {
        *pcQuery = '\0';
    }
    pcFragment = strchr(acPath, '#');
    if (NULL != pcFragment)
    {
        *pcFragment = '\0';
    }

    if (0 != strcmp(acMethod, "GET"))
    {
        mleak_web_prepare_method_error(ptClient);
    }
    else if (0 == strcmp(acPath, "/api/stats"))
    {
        mleak_web_prepare_stats(ptClient);
    }
    else if (0 == strcmp(acPath, "/api/blocks"))
    {
        mleak_web_prepare_blocks(ptClient, 0);
    }
    else if (0 == strcmp(acPath, "/api/blocks-full"))
    {
        mleak_web_prepare_blocks(ptClient, 1);
    }
    else if (0 == strcmp(acPath, "/api/history"))
    {
        mleak_web_prepare_history(ptClient);
    }
    else if (0 == strcmp(acPath, "/"))
    {
        mleak_web_prepare_page(ptClient);
    }
    else
    {
        mleak_web_prepare_not_found(ptClient);
    }

    if (MLEAK_WEB_RESPONSE_NONE == ptClient->iResponse)
    {
        mleak_web_prepare_not_found(ptClient);
    }
    ptClient->uiOutOff = 0;
    ptClient->iState = MLEAK_WEB_CLIENT_WRITING;
}

static int mleak_web_open_listener(void)
{
    struct sockaddr_in tAddress;
    const char *pcBindAddr = g_acBindAddr;
    const char *pcEnvAddr = getenv("MLEAK_WEB_ADDR");
    int iFlag = 1;
    int iFd = -1;

    /* Only one listener may own the port inside a process. A daemon that
       forks keeps the inherited descriptor, and a second thread that binds
       the same address again fails with EADDRINUSE because SO_REUSEADDR
       does not allow two sockets of one process on the same port. */
    if (0 <= g_iListenFd)
    {
        return g_iListenFd;
    }

    if ((NULL != pcEnvAddr) && ('\0' != pcEnvAddr[0]))
    {
        pcBindAddr = pcEnvAddr;
    }
    if ((NULL == pcBindAddr) || ('\0' == pcBindAddr[0]))
    {
        pcBindAddr = MLEAK_WEB_DEFAULT_ADDR_STR;
    }
    (void)snprintf(g_acBindAddr, sizeof(g_acBindAddr), "%s", pcBindAddr);

    iFd = socket(AF_INET, SOCK_STREAM, 0);
    if (0 > iFd)
    {
        return -1;
    }
    (void)setsockopt(iFd, SOL_SOCKET, SO_REUSEADDR, &iFlag, sizeof(iFlag));

    memset(&tAddress, 0, sizeof(tAddress));
    tAddress.sin_family = AF_INET;
    tAddress.sin_port = htons(g_uiBindPort);
    tAddress.sin_addr.s_addr = inet_addr(pcBindAddr);
    if ((INADDR_NONE == tAddress.sin_addr.s_addr) ||
        (0 != bind(iFd, (struct sockaddr *)&tAddress, sizeof(tAddress))) ||
        (0 != listen(iFd, MLEAK_WEB_BACKLOG)))
    {
        (void)close(iFd);
        return -1;
    }

    return iFd;
}

/******************************************************************************
 * Function    : mleak_web_thread
 * Description : Body of the monitor thread, listen and answer forever.
 * Parameters  : pArg [IN] Unused, always NULL.
 * Return      : Never returns.
 * Notes       : The thread is marked untracked for its whole life so its own
 *               allocations never enter the report. Every failure path waits
 *               before it retries, the loop never spins hot.
 ******************************************************************************/
static void mleak_web_client_send_ready(MleakWebClient *ptClient)
{
    if (MLEAK_WEB_RESPONSE_BLOCKS == ptClient->iResponse)
    {
        if (0 == ptClient->iBlocksTailDone)
        {
            ptClient->uiOutLen = 0;
            ptClient->uiOutOff = 0;
            if (ptClient->iFull && (0 == (ptClient->uiRowIndex % MLEAK_FULL_BATCH)))
            {
                (void)usleep(12000);
            }
            do
            {
                mleak_web_append_block_row(ptClient);
            } while (ptClient->iFull && !ptClient->iBlocksTailDone && !ptClient->iOverflow &&
                     (0 != (ptClient->uiRowIndex % MLEAK_FULL_BATCH)) &&
                     (ptClient->uiOutLen + MLEAK_WEB_ROW_BUFFER < sizeof(ptClient->acOut)));
            if (0 != ptClient->iOverflow)
            {
                mleak_web_client_reset(ptClient);
            }
            return;
        }
    }
    if (MLEAK_WEB_RESPONSE_HISTORY == ptClient->iResponse)
    {
        if (0 == ptClient->iHistoryDone)
        {
            ptClient->uiOutLen = 0;
            ptClient->uiOutOff = 0;
            mleak_web_history_append_chunk(ptClient);
            if (0 != ptClient->iOverflow)
            {
                mleak_web_client_reset(ptClient);
            }
            return;
        }
    }
    mleak_web_client_reset(ptClient);
}

static int mleak_web_client_read_request(MleakWebClient *ptClient)
{
    ssize_t sGot = 0;
    size_t uiRoom = 0;
    char *pcEnd = NULL;

    if (MLEAK_WEB_CLIENT_READING != ptClient->iState)
    {
        return 0;
    }

    uiRoom = MLEAK_WEB_REQUEST_MAX - ptClient->uiRequestLen;
    if (0 == uiRoom)
    {
        mleak_web_prepare_request(ptClient);
        return 0;
    }

    sGot = recv(ptClient->iFd, ptClient->acRequest + ptClient->uiRequestLen,
                uiRoom, MSG_DONTWAIT);
    if (0 == sGot)
    {
        return -1;
    }
    if (0 > sGot)
    {
        if (EINTR == errno)
        {
            return 0;
        }
        if ((EAGAIN == errno) || (EWOULDBLOCK == errno))
        {
            return 0;
        }
        return -1;
    }

    ptClient->uiRequestLen += (size_t)sGot;
    ptClient->acRequest[ptClient->uiRequestLen] = '\0';
    pcEnd = strstr(ptClient->acRequest, "\r\n\r\n");
    if (NULL != pcEnd)
    {
        mleak_web_prepare_request(ptClient);
    }
    return 0;
}

static int mleak_web_client_send_output(MleakWebClient *ptClient)
{
    ssize_t sSent = 0;

    if (MLEAK_WEB_CLIENT_WRITING != ptClient->iState)
    {
        return 0;
    }
    if (0 != mleak_web_deadline_expired(ptClient))
    {
        return -1;
    }

    while (ptClient->uiOutOff < ptClient->uiOutLen)
    {
        sSent = send(ptClient->iFd, ptClient->acOut + ptClient->uiOutOff,
                     ptClient->uiOutLen - ptClient->uiOutOff, MSG_NOSIGNAL);
        if (0 == sSent)
        {
            return -1;
        }
        if (0 > sSent)
        {
            if (EINTR == errno)
            {
                continue;
            }
            if ((EAGAIN == errno) || (EWOULDBLOCK == errno))
            {
                return 0;
            }
            return -1;
        }
        ptClient->uiOutOff += (size_t)sSent;
    }

    mleak_web_client_send_ready(ptClient);
    return 0;
}

static int mleak_web_poll_timeout(void)
{
    int iTimeout = 1000;
    int iIndex = 0;
    int iLeft = 0;

    for (iIndex = 0; iIndex < MLEAK_WEB_MAX_CLIENTS; iIndex++)
    {
        if (MLEAK_WEB_CLIENT_FREE == g_aWebClients[iIndex].iState)
        {
            continue;
        }
        iLeft = mleak_web_deadline_remaining_ms(&g_aWebClients[iIndex]);
        if (0 == iLeft)
        {
            return 0;
        }
        if (iLeft < iTimeout)
        {
            iTimeout = iLeft;
        }
    }
    return iTimeout;
}

static void mleak_web_accept_ready(int iListenFd)
{
    int iClientFd = -1;
    int iFlags = 0;
    int iIndex = 0;
    int iFree = -1;

    while (1)
    {
        iClientFd = accept(iListenFd, NULL, NULL);
        if (0 > iClientFd)
        {
            if (EINTR == errno)
            {
                continue;
            }
            return;
        }

        iFlags = fcntl(iClientFd, F_GETFL, 0);
        if (0 <= iFlags)
        {
            (void)fcntl(iClientFd, F_SETFL, iFlags | O_NONBLOCK);
        }

        iFree = -1;
        for (iIndex = 0; iIndex < MLEAK_WEB_MAX_CLIENTS; iIndex++)
        {
            if (MLEAK_WEB_CLIENT_FREE == g_aWebClients[iIndex].iState)
            {
                iFree = iIndex;
                break;
            }
        }
        if (0 > iFree)
        {
            (void)close(iClientFd);
            continue;
        }
        mleak_web_client_init(&g_aWebClients[iFree], iClientFd);
    }
}

static void *mleak_web_thread(void *pArg)
{
    char acError[MLEAK_WEB_ERROR_BUFFER];
    struct pollfd aPollFds[MLEAK_WEB_MAX_CLIENTS + 1];
    int aiClientIndex[MLEAK_WEB_MAX_CLIENTS + 1];
    int iFdCount = 0;
    int iIndex = 0;
    int iListenIndex = 0;
    int iRet = 0;
    int iFlags = 0;

    (void)pArg;
    g_llSessionMs = mleak_web_now_ms();
    g_llNextFullMs = 0;
    mleak_set_thread_untracked(1);

    for (iIndex = 0; iIndex < MLEAK_WEB_MAX_CLIENTS; iIndex++)
    {
        g_aWebClients[iIndex].iFd = -1;
        g_aWebClients[iIndex].iState = MLEAK_WEB_CLIENT_FREE;
    }

    while (0 == g_iWebStop)
    {
        g_iListenFd = mleak_web_open_listener();
        if (0 > g_iListenFd)
        {
            if (0 != g_iWebStop)
            {
                break;
            }
            (void)snprintf(acError, sizeof(acError),
                           "[mleak] web monitor: cannot listen on %s:%u, "
                           "retry in %d s (errno=%d) pid=%d tid=%d\n",
                           g_acBindAddr, g_uiBindPort, MLEAK_WEB_RETRY_SLEEP_SEC,
                           errno, (int)getpid(), (int)pthread_self());
            mleak_log_line(acError);
            sleep(MLEAK_WEB_RETRY_SLEEP_SEC);
            continue;
        }

        iFlags = fcntl(g_iListenFd, F_GETFL, 0);
        if (0 <= iFlags)
        {
            (void)fcntl(g_iListenFd, F_SETFL, iFlags | O_NONBLOCK);
        }

        iListenIndex = 0;
        while (0 == g_iWebStop)
        {
            iFdCount = 0;
            aPollFds[iListenIndex].fd = g_iListenFd;
            aPollFds[iListenIndex].events = POLLIN;
            aPollFds[iListenIndex].revents = 0;
            aiClientIndex[iListenIndex] = -1;
            iFdCount++;

            for (iIndex = 0; iIndex < MLEAK_WEB_MAX_CLIENTS; iIndex++)
            {
                if (MLEAK_WEB_CLIENT_FREE == g_aWebClients[iIndex].iState)
                {
                    continue;
                }
                if (0 != mleak_web_deadline_expired(&g_aWebClients[iIndex]))
                {
                    mleak_web_client_reset(&g_aWebClients[iIndex]);
                    continue;
                }
                aPollFds[iFdCount].fd = g_aWebClients[iIndex].iFd;
                aPollFds[iFdCount].events =
                    (MLEAK_WEB_CLIENT_READING == g_aWebClients[iIndex].iState)
                        ? POLLIN : POLLOUT;
                aPollFds[iFdCount].revents = 0;
                aiClientIndex[iFdCount] = iIndex;
                iFdCount++;
            }

            iRet = poll(aPollFds, (nfds_t)iFdCount, mleak_web_poll_timeout());
            if (iRet < 0)
            {
                if (EINTR == errno)
                {
                    continue;
                }
                break;
            }
            if (0 == iRet)
            {
                continue;
            }

            if (0 != (aPollFds[iListenIndex].revents & POLLIN))
            {
                mleak_web_accept_ready(g_iListenFd);
            }
            if (0 != (aPollFds[iListenIndex].revents &
                      (POLLERR | POLLHUP | POLLNVAL)))
            {
                break;
            }

            for (iIndex = 1; iIndex < iFdCount; iIndex++)
            {
                int iClient = aiClientIndex[iIndex];
                MleakWebClient *ptClient = &g_aWebClients[iClient];

                if (0 != (aPollFds[iIndex].revents &
                          (POLLERR | POLLHUP | POLLNVAL)))
                {
                    mleak_web_client_reset(ptClient);
                    continue;
                }
                if (0 != (aPollFds[iIndex].revents & POLLIN))
                {
                    if (0 != mleak_web_client_read_request(ptClient))
                    {
                        mleak_web_client_reset(ptClient);
                        continue;
                    }
                }
                if (0 != (aPollFds[iIndex].revents & POLLOUT))
                {
                    if (0 != mleak_web_client_send_output(ptClient))
                    {
                        mleak_web_client_reset(ptClient);
                    }
                }
            }
        }

        (void)close(g_iListenFd);
        g_iListenFd = -1;
        if (0 != g_iWebStop)
        {
            break;
        }
    }

    for (iIndex = 0; iIndex < MLEAK_WEB_MAX_CLIENTS; iIndex++)
    {
        mleak_web_client_reset(&g_aWebClients[iIndex]);
    }
    return NULL;
}

void mleak_web_fork_prepare(void)
{
    (void)pthread_mutex_lock(&g_tHistLock);
}

void mleak_web_fork_parent(void)
{
    (void)pthread_mutex_unlock(&g_tHistLock);
}

void mleak_web_fork_child(void)
{
    int iIndex = 0;

    g_uiSessionCount = 0;
    (void)pthread_mutex_unlock(&g_tHistLock);

    /* The inherited listening socket stays open. The child keeps it and
       serves the same port, so it must not bind the address again. */
    g_iListenInherited = (0 <= g_iListenFd) ? 1 : 0;

    for (iIndex = 0; iIndex < MLEAK_WEB_MAX_CLIENTS; iIndex++)
    {
        if (0 <= g_aWebClients[iIndex].iFd)
        {
            (void)close(g_aWebClients[iIndex].iFd);
        }
        g_aWebClients[iIndex].iFd = -1;
        g_aWebClients[iIndex].iState = MLEAK_WEB_CLIENT_FREE;
        g_aWebClients[iIndex].iHasSnapshot = 0;
    }
    g_iWebRestartPending = 1;
}

static int mleak_web_start_listener_only(void);

int mleak_web_restart_after_fork(void)
{
    int iRet = 0;

    if (0 == g_iWebRestartPending)
    {
        return 0;
    }
    g_iWebRestartPending = 0;

    if (0 != g_iListenInherited)
    {
        /* The parent process keeps the listening socket and serves it. The
           child only needs a new sampler, because the sampler thread does
           not survive the fork. */
        iRet = mleak_web_start_listener_only();
        if (0 != iRet)
        {
            mleak_log_line("[mleak] web monitor: cannot restart the sampler "
                           "after fork\n");
        }
        return iRet;
    }
    iRet = mleak_web_start(g_acBindAddr, g_uiBindPort);
    if (0 != iRet)
    {
        mleak_log_line("[mleak] web monitor: cannot restart after fork\n");
    }
    return iRet;
}

/******************************************************************************
 * Function    : mleak_web_start
 * Description : Start the sampler and listener threads of the web monitor.
 * Parameters  : pcAddr [IN] Address to bind, for example "127.0.0.1".
 *               uiPort [IN] TCP port to listen on.
 * Return      : 0 when both threads run, -1 when startup cannot complete.
 * Notes       : If the listener cannot start, the sampler is stopped and joined.
 *               Tracking is switched off around pthread_create so thread setup
 *               allocations stay out of the report. In a forked child this is
 *               called only after real fork has returned to the caller context.
 ******************************************************************************/
/******************************************************************************
 * Function    : mleak_web_start_listener_only
 * Description : Start only the listener thread for an inherited socket.
 * Parameters  : None
 * Return      : 0 when the thread runs, -1 when it cannot be created.
 * Notes       : Used by the forked child. The sampler thread does not
 *               survive the fork, so the child starts it separately.
 ******************************************************************************/
static int mleak_web_start_listener_only(void)
{
    pthread_attr_t tAttr;
    int iListenerRet = 0;
    int iSamplerRet = 0;

    (void)pthread_attr_init(&tAttr);
    mleak_set_thread_untracked(1);
    /* The sampler thread does not survive a fork, so the child restarts it.
       The listener thread is restarted as well, but it reuses the inherited
       descriptor instead of binding the port a second time. */
    iSamplerRet = pthread_create(&g_tSamplerThread, &tAttr,
                                 mleak_web_sampler_thread, NULL);
    if (0 == iSamplerRet)
    {
        iListenerRet = pthread_create(&g_tListenerThread, &tAttr,
                                      mleak_web_thread, NULL);
    }
    mleak_set_thread_untracked(0);
    (void)pthread_attr_destroy(&tAttr);

    if (0 != iSamplerRet)
    {
        return -1;
    }
    if (0 != iListenerRet)
    {
        g_iWebStop = 1;
        (void)pthread_join(g_tSamplerThread, NULL);
        return -1;
    }
    (void)pthread_detach(g_tSamplerThread);
    (void)pthread_detach(g_tListenerThread);
    return 0;
}

int mleak_web_start(const char *pcAddr, unsigned int uiPort)
{
    pthread_attr_t tAttr;
    int iSamplerRet = 0;
    int iListenerRet = 0;

    if ((NULL == pcAddr) || ('\0' == pcAddr[0]))
    {
        pcAddr = MLEAK_WEB_DEFAULT_ADDR_STR;
    }

    (void)snprintf(g_acBindAddr, sizeof(g_acBindAddr), "%s", pcAddr);
    g_uiBindPort = uiPort;
    g_iWebStop = 0;

    mleak_web_history_read_env(g_uiBindPort);
    (void)mleak_web_history_load();

    (void)pthread_attr_init(&tAttr);
    mleak_set_thread_untracked(1);
    iSamplerRet = pthread_create(&g_tSamplerThread, &tAttr,
                                 mleak_web_sampler_thread, NULL);
    if (0 == iSamplerRet)
    {
        iListenerRet = pthread_create(&g_tListenerThread, &tAttr,
                                      mleak_web_thread, NULL);
    }
    mleak_set_thread_untracked(0);

    if (0 == iSamplerRet)
    {
        if (0 != iListenerRet)
        {
            g_iWebStop = 1;
            (void)pthread_join(g_tSamplerThread, NULL);
        }
        else
        {
            (void)pthread_detach(g_tSamplerThread);
            (void)pthread_detach(g_tListenerThread);
        }
    }
    (void)pthread_attr_destroy(&tAttr);

    if ((0 != iSamplerRet) || (0 != iListenerRet))
    {
        mleak_log_line("[mleak] web monitor: cannot start the listener thread\n");
        return -1;
    }

    return 0;
}

