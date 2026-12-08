'use strict';
const legacyAnchors=new Set(['#recipes','#imports','#adminPanel']);
if(location.pathname==='/'&&legacyAnchors.has(location.hash)){
 location.replace('/recipes'+(location.hash==='#recipes'?'':location.hash));
}
const stage=document.getElementById('heat-screen');
const control=document.getElementById('motion-toggle');
if(stage&&control){
 const reduced=window.matchMedia('(prefers-reduced-motion: reduce)');
 let paused=false;
 function sync(){
  stage.dataset.paused=String(paused||reduced.matches);
  control.hidden=reduced.matches;
  control.textContent=paused?'Play motion':'Pause motion';
 }
 control.addEventListener('click',()=>{paused=!paused;sync();});
 reduced.addEventListener?.('change',sync);
 sync();
}
