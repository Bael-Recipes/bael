'use strict';
const $=id=>document.getElementById(id);
const state={recipes:[],imports:[],csrf:'',admin:false,galleryError:'',recipePending:false};
const node=(tag,text='',className='')=>{const n=document.createElement(tag);if(text)n.textContent=text;if(className)n.className=className;return n;};
const link=(text,path,style='')=>{const n=node('a',text,style);n.href=path;return n;};
const button=(text,style,fn)=>{const n=node('button',text,style);n.type='button';n.addEventListener('click',fn);return n;};
const safePath=(candidate,prefix)=>typeof candidate==='string'&&candidate.startsWith(prefix)&&!candidate.startsWith('//')?candidate:'';
const text=(x)=>typeof x==='string'?x:'';
const status=(id,msg,bad=false)=>{const n=$(id);n.textContent=msg;n.classList.toggle('error',bad);};
async function api(path,method='GET',data=null){
 const opts={method,credentials:'same-origin'};
 if(data instanceof FormData)opts.body=data;
 else if(data!==null){opts.headers={'Content-Type':'application/json'};opts.body=JSON.stringify(data);}
 const res=await fetch(path,opts);
 const result=await res.json().catch(()=>({}));
 if(!res.ok)throw new Error(result.error||'Request failed ('+res.status+'). Please try again.');
 return result;
}
function publicPath(r){return safePath(r.url,'/recipes/')||'/recipes/'+encodeURIComponent(r.id);}
function photo(r,priority=false){
 const src=safePath(r.photo_url,'/recipe-photos/');if(!src)return null;
 const img=node('img');img.src=src;img.alt=r.photo_alt||r.title;img.decoding='async';
 if(priority)img.fetchPriority='high';else img.loading='lazy';return img;
}
function meta(r){
 const parts=[];
 if(r.total_minutes)parts.push(r.total_minutes+' min');
 if(r.servings)parts.push('Serves '+r.servings);
 if(r.author)parts.push('By '+r.author);
 return parts.join(' · ');
}
function renderHero(){
 const r=state.recipes.find(r=>r.photo_url),hero=$('hero');
 hero.replaceChildren();hero.classList.toggle('home-opening--featured',Boolean(r));
 const copy=node('div','','hero-copy');
 if(!r){
  const h=node('h1','Recipes and food science.');h.id='homeTitle';
  copy.append(h,node('p','Find something to cook. Then find out what makes it work.','lede'));hero.append(copy);return;
 }
 const h=node('h1',r.title);h.id='homeTitle';
 copy.append(node('p','Featured recipe','section-label'),h);
 if(r.description)copy.append(node('p',r.description,'lede'));
 if(meta(r))copy.append(node('p',meta(r),'feature-meta'));
 const actions=node('div','','actions');actions.append(link('View recipe',publicPath(r),'button'));
 if(r.science)actions.append(link('The science',publicPath(r)+'#science','text-link'));
 copy.append(actions);hero.append(copy);
 const imageLink=link('',publicPath(r),'feature-image');imageLink.setAttribute('aria-label','View '+r.title);
 imageLink.append(photo(r,true));hero.append(imageLink);
}
function renderGallery(){
 const q=$('searchInput').value.trim().toLowerCase();
 const list=state.recipes.filter(r=>[r.title,r.description,r.science,r.author,...(r.ingredients||[])].filter(Boolean).join(' ').toLowerCase().includes(q));
 $('recipeCount').textContent=q?list.length+' found':'';
 const grid=$('recipeGrid');grid.replaceChildren();
 if(!list.length&&!state.galleryError){
  grid.append(node('p',q?'No recipes match that search.':'No recipes published yet.','empty'));
  return;
 }
 list.forEach(r=>{
  const card=node('article','','recipe-card');const a=link('',publicPath(r));
  const img=photo(r);if(img){img.alt='';const media=node('div','','card-photo');media.append(img);a.append(media);}
  else card.classList.add('recipe-card--no-photo');
  const label=node('div','','card-copy');label.append(node('h3',r.title));
  if(meta(r))label.append(node('p',meta(r),'muted'));
  if(r.science)label.append(node('span','Science notes','note-tag'));
  a.append(label);card.append(a);grid.append(card);
 });
}
function listRow(title, url){
 const li=node('li');li.append(link(title,url));return li;
}
function renderImports(){
 const list=$('importsList');list.replaceChildren();
 if(!state.imports.length)list.append(node('li','No imports in this session.','muted'));
 state.imports.forEach(r=>list.append(listRow(r.title,'/my-recipes/'+encodeURIComponent(r.id))));
}
function renderAdmin(){
 $('adminControls').hidden=!state.admin;$('loginForm').hidden=state.admin;
 const published=$('adminPublishedList'), imports=$('adminImportsList');
 published.replaceChildren();imports.replaceChildren();
 if(!state.admin)return;
 if(!state.recipes.length)published.append(node('li','Nothing published yet.','muted'));
 if(!state.imports.length)imports.append(node('li','No imports in this session.','muted'));
 state.recipes.forEach(r=>{
  const li=listRow(r.title,publicPath(r)), actions=node('div','','actions');
  const edit=button('Edit','button secondary compact',()=>fillEditor(r,true));
  edit.setAttribute('aria-label','Edit '+r.title);actions.append(edit);
  const study=node('a','Study pack','button secondary compact');
  study.href='/admin/study/'+encodeURIComponent(r.id);
  study.setAttribute('aria-label','Study pack for '+r.title);
  actions.append(study);
  const remove=button('Delete','button secondary compact',async()=>{
   if(!confirm('Delete “'+r.title+'” from the public collection?'))return;
   try{await api('/api/recipes/'+r.id,'DELETE',{csrf:state.csrf});
    state.recipes=state.recipes.filter(x=>x.id!==r.id);
    if($('editingRecipeId').value===String(r.id))clearEditor();refresh();status('recipeStatus','Recipe deleted.');
   }catch(e){status('recipeStatus',e.message,true);}
  });
  remove.setAttribute('aria-label','Delete '+r.title);actions.append(remove);li.append(actions);published.append(li);
 });
 state.imports.forEach(r=>{
  const li=listRow(r.title,'/my-recipes/'+encodeURIComponent(r.id));
  li.append(button('Review import','button secondary compact',()=>fillEditor(r,false)));imports.append(li);
 });
}
function refresh(){renderHero();renderGallery();renderImports();renderAdmin();}
function clearEditor(){
 $('recipeForm').reset();$('editingRecipeId').value='';$('editorHeading').textContent='New recipe';
 $('publishButton').textContent='Publish recipe';$('cancelEditButton').hidden=true;
 $('currentPhoto').hidden=true;$('currentPhoto').removeAttribute('src');$('removePhotoRow').hidden=true;
 status('recipeStatus','');
}
function fillEditor(r,published){
 clearEditor();$('adminPanel').open=true;$('editingRecipeId').value=published?String(r.id):'';
 $('editorHeading').textContent=published?'Edit recipe':'Review imported recipe';
 $('recipeTitle').value=r.title;$('recipeDescription').value=text(r.description);
 $('recipeIngredients').value=r.ingredients.join('\n');$('recipeSteps').value=r.steps.join('\n');
 $('recipeScience').value=text(r.science);$('recipeSource').value=text(r.source_url);
 $('recipeAuthor').value=text(r.author);$('recipeTime').value=r.total_minutes??'';$('recipeServings').value=r.servings??'';
 $('recipePhotoAlt').value=text(r.photo_alt);const src=safePath(r.photo_url,'/recipe-photos/');
 if(src){$('currentPhoto').src=src;$('currentPhoto').hidden=false;$('removePhotoRow').hidden=false;}
 $('publishButton').textContent=published?'Save changes':'Publish recipe';$('cancelEditButton').hidden=false;
 $('recipeTitle').focus();
}
function syncAdminAnchor(){if(location.hash==='#adminPanel')$('adminPanel').open=true;}
addEventListener('hashchange',syncAdminAnchor);syncAdminAnchor();
$('searchInput').addEventListener('input',renderGallery);
$('cancelEditButton').addEventListener('click',()=>{clearEditor();$('recipeTitle').focus();});
$('recipePhoto').addEventListener('change',()=>{if($('recipePhoto').files.length)$('removePhoto').checked=false;});
$('removePhoto').addEventListener('change',()=>{if($('removePhoto').checked)$('recipePhoto').value='';});
$('loginForm').addEventListener('submit',async e=>{
 e.preventDefault();const submit=e.submitter;submit.disabled=true;
 try{const d=await api('/api/login','POST',{password:$('adminPassword').value,csrf:state.csrf});state.csrf=d.csrf;state.admin=d.authenticated;
  $('loginForm').reset();renderAdmin();$('recipeTitle').focus();
 }catch(err){status('loginStatus',err.message,true);}finally{submit.disabled=false;}
});
$('logoutBtn').addEventListener('click',async()=>{
 try{const d=await api('/api/logout','POST',{csrf:state.csrf});state.csrf=d.csrf;state.admin=d.authenticated;clearEditor();renderAdmin();$('adminPassword').focus();status('loginStatus','Signed out.');}catch(err){status('recipeStatus',err.message,true);}
});
$('importForm').addEventListener('submit',async e=>{
 e.preventDefault();const b=e.submitter;b.disabled=true;
 try{const {recipe}=await api('/api/import','POST',{url:$('importUrl').value,csrf:state.csrf});location.assign('/my-recipes/'+encodeURIComponent(recipe.id));}
 catch(err){status('importStatus',err.message,true);}finally{b.disabled=false;}
});
$('recipeForm').addEventListener('submit',async e=>{
 e.preventDefault();if(state.recipePending)return;
 const b=$('publishButton'),id=$('editingRecipeId').value;
 const file=$('recipePhoto').files[0];
 if(file&&file.size>5*1024*1024){status('recipeStatus','Keep the photo under 5 MB.',true);return;}
 const lines=id=>$(id).value.split(/\r?\n/).map(x=>x.trim()).filter(Boolean);
 const number=id=>$(id).value===''?null:Number($(id).value);
 const body={title:$('recipeTitle').value.trim(),description:$('recipeDescription').value.trim(),ingredients:lines('recipeIngredients'),steps:lines('recipeSteps'),
  science:$('recipeScience').value,author:$('recipeAuthor').value,total_minutes:number('recipeTime'),servings:number('recipeServings'),
  photo_alt:$('recipePhotoAlt').value,remove_photo:$('removePhoto').checked,source_url:$('recipeSource').value.trim(),csrf:state.csrf};
 if(!body.title||!body.ingredients.length||!body.steps.length){status('recipeStatus','Add a title, at least one ingredient and one method step.',true);return;}
 const requestBody=file?new FormData():body;
 if(file){requestBody.append('recipe',JSON.stringify(body));requestBody.append('photo',file);}
 state.recipePending=true;b.disabled=true;status('recipeStatus',id?'Saving changes…':'Publishing recipe…');
 try{const {recipe}=await api(id?'/api/recipes/'+id:'/api/recipes',id?'PUT':'POST',requestBody);
  state.recipes=id?state.recipes.map(r=>r.id===recipe.id?recipe:r):[recipe,...state.recipes];
  clearEditor();refresh();const result=$('recipeStatus');result.replaceChildren(document.createTextNode(id?'Changes saved. ':'Recipe published. '),link('Open recipe page',publicPath(recipe),'text-link'));
 }catch(err){status('recipeStatus',err.message,true);}finally{state.recipePending=false;b.disabled=false;}
});
(async()=>{
 const [session,gallery,imports]=await Promise.allSettled([api('/api/session'),api('/api/recipes'),api('/api/imports')]);
 if(session.status==='fulfilled'){state.admin=session.value.authenticated;state.csrf=session.value.csrf;}
 else status('loginStatus','Could not start the session. Refresh and try again.',true);
 if(gallery.status==='fulfilled')state.recipes=gallery.value.recipes;
 else {state.galleryError=gallery.reason.message;status('galleryStatus',state.galleryError,true);}
 if(imports.status==='fulfilled')state.imports=imports.value.recipes;
 else status('importsStatus','Could not load private imports.',true);
 refresh();
})();
