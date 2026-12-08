'use strict';
const recipeArticle=document.querySelector('[data-progress-key]');
if(recipeArticle){
 const inputs=[...recipeArticle.querySelectorAll('[data-check]')];
 const key='bael-checks:'+recipeArticle.dataset.progressKey;
 let done=new Set();
 try{
   const raw=localStorage.getItem(key);
   if(raw!==null){const items=JSON.parse(raw);if(Array.isArray(items))done=new Set(items);}
   else{
     const parts=recipeArticle.dataset.progressKey.match(/^(public|private)-(\d+)$/);
     if(parts){
       const legacy='bael-progress:'+(parts[1]==='private'?'personal':'public')+':'+parts[2]+':';
       for(const [oldName,newName] of [['ingredients','ingredient'],['steps','step']]){
         const list=JSON.parse(localStorage.getItem(legacy+oldName)||'[]');
         if(Array.isArray(list))for(const i of list)if(Number.isInteger(i)&&i>=0)done.add(newName+'-'+i);
       }
     }
   }
 }catch{}
 const reset=document.getElementById('resetChecks');
 function save(){
   try{localStorage.setItem(key,JSON.stringify([...done]));}catch{}
   if(reset)reset.hidden=done.size===0;
 }
 for(const input of inputs){
   input.checked=done.has(input.dataset.check);
   input.addEventListener('change',()=>{if(input.checked)done.add(input.dataset.check);else done.delete(input.dataset.check);save();});
 }
 if(reset){reset.hidden=done.size===0;reset.addEventListener('click',()=>{done.clear();inputs.forEach(input=>input.checked=false);save();inputs[0]?.focus();});}
 const tabs=[document.getElementById('recipe-tab'),document.getElementById('science-tab')];
 const panels=[document.getElementById('recipe'),document.getElementById('science')];
 if(tabs.every(Boolean)&&panels.every(Boolean)){
   tabs[0].parentElement.setAttribute('role','tablist');
   tabs.forEach((tab,i)=>{
     tab.setAttribute('role','tab');tab.setAttribute('aria-controls',panels[i].id);
     panels[i].setAttribute('role','tabpanel');panels[i].setAttribute('aria-labelledby',tab.id);panels[i].tabIndex=0;
     tab.addEventListener('keydown',e=>{
       let next;
       if(e.key==='Home')next=0;else if(e.key==='End')next=1;else if(e.key==='ArrowRight'||e.key==='ArrowLeft')next=1-i;else if(e.key===' '){e.preventDefault();tab.click();return;}else return;
       e.preventDefault();tabs[next].focus({preventScroll:true});tabs[next].click();
     });
     tab.addEventListener('click',e=>{
       if(e.ctrlKey||e.metaKey||e.altKey||e.shiftKey)return;
       e.preventDefault();
       if(location.hash!==tab.hash)history.pushState(null,'',tab.hash);
       select(false);
     });
   });
   function select(scroll){
     const selected=location.hash==='#science'?1:0;
     tabs.forEach((tab,i)=>{tab.setAttribute('aria-selected',String(i===selected));tab.tabIndex=i===selected?0:-1;panels[i].hidden=i!==selected;});
     if(scroll&&(location.hash==='#science'||location.hash==='#recipe'))panels[selected].scrollIntoView?.({block:'start'});
   }
   addEventListener('hashchange',()=>select(true));
   select(Boolean(location.hash));
 }
}
