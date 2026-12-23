importScripts("page.js");
let connection=null;
const host="com.fangguo.autobatch.local";
function mark(tabId,text,title,color="#167458"){
  chrome.action.setBadgeBackgroundColor({tabId,color}).catch(()=>{});
  chrome.action.setBadgeText({tabId,text}).catch(()=>{});
  chrome.action.setTitle({tabId,title}).catch(()=>{});
}
chrome.action.onClicked.addListener(tab=>{
  if(!/^https:\/\/fangguo\.com\/factory\/usual\/orderReview(?:[?#]|$)/.test(tab.url||"")){
    mark(tab.id,"页","请在方果工厂端订单审核页点击","#b95721");return;
  }
  if(connection){
    if(connection.id!==tab.id){mark(tab.id,"忙","请在原审核页点击扩展断开连接","#b95721");return;}
    connection.port.disconnect();connection=null;mark(tab.id,"","已断开，点击重新连接");return;
  }
  const port=chrome.runtime.connectNative(host);
  connection={id:tab.id,port};
  mark(tab.id,"…","连接桌面软件");
  port.onDisconnect.addListener(()=>{
    const error=chrome.runtime.lastError?.message;
    if(connection?.port===port){connection=null;mark(tab.id,"!","请先启动方果自动建批，再点击扩展。"+(error||""),"#b95721");}
  });
  port.onMessage.addListener(async cmd=>{
    let reply;
    try{
      const [frame]=await chrome.scripting.executeScript({target:{tabId:tab.id},func:fangguoPage,args:[cmd]});
      reply=frame?.result||{error:"页面已切换，请重新连接审核页"};
    }catch(e){reply={error:"无法访问审核页，请返回原页面并重新连接"};}
    if(connection?.port!==port)return;
    mark(tab.id,reply.error?"!":"连",reply.error||"已连接，点击断开",reply.error?"#b95721":"#167458");
    port.postMessage({...reply,id:cmd.id});
  });
});
chrome.tabs.onRemoved.addListener(id=>{
  if(connection?.id===id){connection.port.disconnect();connection=null;}
});
