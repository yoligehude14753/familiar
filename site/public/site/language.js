const en = new URLSearchParams(location.search).get('lang') === 'en'
const tr = (zh, english) => en ? english : zh
const languageLink = document.querySelector('.switchLang')
function alternate(){
 const link = new URL(location.href)
 if (en) link.searchParams.delete('lang')
 else link.searchParams.set('lang','en')
 if(document.body.classList.contains('downloading')){
  link.searchParams.delete('step')
  languageLink.href=link.href
  return
 }
 const section = [...document.querySelectorAll('main section[id]')].find(el=>{
   const {top,bottom}=el.getBoundingClientRect()
   return top<=innerHeight*.48 && bottom>=innerHeight*.48
 })
 link.hash = section?.id === 'home' ? '' : section?.id || ''
 const step=section?.querySelector('.stage')?.dataset.step
 if(step)link.searchParams.set('step',step)
 else link.searchParams.delete('step')
 languageLink.href=link.href
}
languageLink.addEventListener('click',alternate)
languageLink.addEventListener('focus',alternate)
languageLink.addEventListener('pointerenter',alternate)
if (en) {
 document.documentElement.lang='en'
 document.title='Familiar · Your personal AI agent'
 document.querySelector('meta[name=description]').content='Familiar connects your conversations, devices, and tools so you can pick up where you left off.'
 const get=s=>document.querySelector(s)
 const label=(s,text)=>get(s).setAttribute('aria-label',text)
 label('.nav a','Familiar home')
 label('.repo','GitHub repository')
 label('.chick','Say hello to Mili')
 label('.platforms','Choose a platform')
 label('.explore','Explore features')
 label('.bye','Change Mili’s outfit')
 label('footer a','Back to top')
 label('.close','Close')
 get('.bye').title='Change Mili’s outfit'
 get('#mili-look').textContent='Outfit 1 of 8. Classic shell, cheering'
 languageLink.textContent='中文'
 languageLink.hreflang='zh-CN'
 languageLink.lang='zh-CN'
 languageLink.href='?lang=zh'
 get('.nav [data-download]').textContent='Download'
 get('.tag').textContent='A personal agent with one shared memory'
 get('.about > span').textContent='Familiar connects what you’ve shared across devices, chats, and tools. Pick up a task, plan your day, or switch AI assistants without repeating yourself.'
 get('.faq h2').textContent='FAQs'
 get('.faq .quick').lastChild.textContent='Quick Start'
 get('.end h2').textContent='Bring Mili home'
 get('.end [data-download]').lastChild.textContent='Download Familiar'
 const links=get('footer div').querySelectorAll('a')
 links[1].textContent='Privacy'
 links[1].hash='privacy-en'
 links[2].textContent='Hosting'
 links[2].hash='hosting-en'
 links[3].textContent='License'
}
