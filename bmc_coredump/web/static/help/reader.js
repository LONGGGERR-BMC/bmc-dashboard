
const box=document.querySelector('dialog');box.onclick=()=>box.close();
for(let img of document.querySelectorAll('figure img')){img.onclick=()=>{box.querySelector('img').src=img.src;box.showModal();box.scrollTo(0,0)};img.onkeydown=e=>{if(e.key==='Enter')img.click()}}

const search = document.querySelector('input[type=search]');
const links = [...document.querySelectorAll('nav details a')];
const groups = [...document.querySelectorAll('nav details')];
const entries = links.map(link => {
  const section = document.querySelector(link.hash);
  const text = section.matches('article') ? section.textContent : '';
  return {link, text: (link.textContent + ' ' + text).toLowerCase()};
});
function locate() {
  const current = links.find(link => link.hash === location.hash);
  for (const link of links) link.removeAttribute('aria-current');
  for (const group of groups) group.open = current ? group.contains(current) : group === groups[0];
  if (current) {
    current.setAttribute('aria-current','location');
    current.scrollIntoView({block:'nearest'});
  }
}
function filter() {
  const term = search.value.trim().toLowerCase();
  for (const {link,text} of entries) link.hidden = !text.includes(term);
  for (const group of groups) {
    group.hidden = !group.querySelector('a:not([hidden])');
    group.open = !!term && !group.hidden;
  }
  document.querySelector('.guideTools small').hidden = groups.some(group => !group.hidden);
  if (!term) locate();
}
search.addEventListener('input', filter);
window.addEventListener('hashchange', () => { search.value = ''; filter(); });
locate();
