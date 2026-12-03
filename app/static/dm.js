/* DefendMe pages that use dm.css (Question bank, Case library, Resources, Defend flow).
   Mirrors the app's light/dark choice (data-theme on <html>) onto the classes the prototype styles use,
   and gives the glass cards the prototype's pointer glow. */
(function(){
const r=document.documentElement,b=document.body;
function sync(){const d=r.getAttribute('data-theme')==='dark';b.classList.add('qbpage');b.classList.toggle('qbdark',d);
 document.querySelectorAll('.qbp').forEach(x=>x.classList.toggle('dark',d))}
sync();new MutationObserver(sync).observe(r,{attributes:true,attributeFilter:['data-theme']});
if(document.getElementById('qbslot'))return; /* the Question bank script adds its own pointer glow */
document.addEventListener('pointermove',e=>{const c=e.target.closest&&e.target.closest('.mode.gl,.dmtype');if(!c||matchMedia('(prefers-reduced-motion: reduce)').matches)return;
 const q=c.getBoundingClientRect(),x=(e.clientX-q.left)/q.width,y=(e.clientY-q.top)/q.height;c.style.setProperty('--mx',x*100+'%');c.style.setProperty('--my',y*100+'%')});
})();
