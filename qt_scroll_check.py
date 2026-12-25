"""Offline Qt WebEngine virtual-list regression fixture. Run via test_virtual."""
import sys,tempfile,json
from pathlib import Path
from PySide6.QtWidgets import QApplication,QStackedWidget,QWidget
from PySide6.QtCore import Qt,QTimer
from embedded import Browser
app=QApplication([])
stack=QStackedWidget()
stack.setAttribute(Qt.WA_DontShowOnScreen)
tmp=tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
b=Browser(Path(tmp.name),stack)
stack.addWidget(b)
stack.addWidget(QWidget())
stack.resize(1170,820)
stack.show()
html="""<div>批次管理 订单审核 (123)</div>
<div>推单日期 <span class="el-date-editor"><input value="2026-12-19 00:00:00"><input value="2026-12-25 23:59:59"></span></div>
<div>全部结果(37条)</div>
<div class="order-review-table-wrap"><div class="vue-recycle-scroller" style="height:200px;overflow:auto">
<div class="virtual-table-row-th"></div><div id="data" style="height:1850px"></div></div></div>
<script>
const cols=['序号','推送时间','订单号','条码','材质','颜色','审核状态','挂起状态'];
document.querySelector('.virtual-table-row-th').innerHTML=cols.map(c=>'<span class="virtual-table-row-td">'+c+'</span>').join('');
const root=document.querySelector('.vue-recycle-scroller');
function paint(){
 let start=Math.floor(root.scrollTop/50);
 let rows='';
 for(let i=start+1;i<=Math.min(37,start+13);i++)
  rows+='<div style="position:absolute;top:100px" class="virtual-table-row-tr">'+cols.map(c=>'<span>'+i+'</span>').join('')+'</div>';
 document.querySelector('#data').innerHTML=rows;
}
root.onscroll=()=>requestAnimationFrame(paint);paint()
</script>"""
from embedded import URL
from PySide6.QtCore import QUrl
import queue,time
answer=queue.Queue()
n=int(sys.argv[1])
html=html.replace("37",str(n)).replace("1850px",str(n*50)+"px")
def poll():
 if answer.empty():
  QTimer.singleShot(100,poll)
  return
 result=answer.get()
 rows=result.get("rows",[])
 print(n,len(rows),result.get("error"),flush=True)
 app.exit(0 if [int(r["序号"]) for r in rows]==list(range(1,n+1)) else 1)
def run():
 stack.setCurrentIndex(1)
 b.setEnabled(False)
 b.request((dict(op="status",expires=int(time.time()*1000)+7000),answer))
 check_status()
def check_status():
 if answer.empty():
  QTimer.singleShot(50,check_status)
  return
 status=answer.get()
 if status.get("factory")!="123":
  print("status failed",status,flush=True)
  app.exit(3)
  return
 b.script=b.script.replace('  async function run(){','  async function run(){if(cmd.op==="query")return {rows:await read()};').replace('    const current=info();','    return; const current=info();')
 b.request((dict(op="query",expires=int(time.time()*1000)+18000),answer))
 poll()
b.loadFinished.connect(lambda ok:QTimer.singleShot(300,run))
b.setHtml(html,QUrl(URL))
QTimer.singleShot(22000,lambda:app.exit(2))
code=app.exec()
b.dispose()
sys.exit(code)
