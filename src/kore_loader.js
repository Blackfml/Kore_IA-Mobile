// Kore loader template — shared by the app.asar injector (kore_asar.py) and
// the Electron shim (kore_shim/main.js). Os placeholders KORE_BASE/KORE_TOKEN
// (com prefixo de dois underscores em cada lado) são substituídos por valores
// JSON.stringify() antes da execução — não os cite literalmente nos
// comentários: o injector troca apenas a 1ª ocorrência de cada um.
(function(){
if(window.__koreLoaderStarted)return;window.__koreLoaderStarted=true;
var base=__KORE_BASE__,tok=__KORE_TOKEN__;
window.__KORE_TOKEN__=tok;
var origFetch=window.fetch;
if(typeof origFetch==='function'&&!origFetch.__koreWrapped){
var wf=function(input,init){
try{
var reqUrl=typeof input==='string'?input:(input&&typeof input.url==='string'?input.url:String(input||''));
if(reqUrl.indexOf(base)===0){
var nextInit=Object.assign({},init||{});
var hdrs=new Headers(nextInit.headers||(input&&input.headers)||undefined);
hdrs.set('X-Kore-Token',tok);
nextInit.headers=hdrs;
return origFetch.call(this,input,nextInit);}
}catch(e){}
return origFetch.apply(this,arguments);
};
wf.__koreWrapped=true;window.fetch=wf;
}
function load(n){
if(window.__koreMounted)return;
var s=document.createElement('script');
s.id='kore-runtime-script';s.async=true;
s.src=base+'/kore.js?t='+encodeURIComponent(tok)+'&v=kore1';
s.onload=function(){window.__koreMounted=true;};
s.onerror=function(){s.remove();if(n<15)setTimeout(function(){load(n+1);},2000);};
document.head.appendChild(s);
}
if(document.readyState==='loading')document.addEventListener('DOMContentLoaded',function(){load(0);});
else load(0);
})();
