// A silver penumbra with a soft white centre, drawn behind the page content.
(() => {
  const canvas = document.querySelector('.light')
  const ctx = canvas.getContext('2d')
  const motion = matchMedia('(prefers-reduced-motion: reduce)')
  if (!ctx) return

  const lifetime = 470, spacing = 4, maxPoints = 50
  const points = []
  let frame = 0, last = null, carry = 0
  const brushes = [
    ['147,153,161', [[0,0.082],[.28,.065],[.53,.03],[.78,.007],[1,0]]],
    ['255,255,255', [[0,.41],[.2,.31],[.52,.10],[.8,.015],[1,0]]]
  ].map(([color, stops]) => {
    const tip = document.createElement('canvas')
    tip.width = tip.height = 128
    const c = tip.getContext('2d')
    const grad = c.createRadialGradient(64,64,0,64,64,64)
    stops.forEach(([r,a])=>grad.addColorStop(r,'rgba('+color+','+a+')'))
    c.fillStyle=grad
    c.fillRect(0,0,128,128)
    return tip
  })

  function clear() {
    if(frame) cancelAnimationFrame(frame)
    frame=0
    points.length=0
    last=null
    ctx.clearRect(0,0,innerWidth+2,innerHeight+2)
  }
  function fit() {
    clear()
    // Low resolution is intentional for the diffuse light, including on retina.
    canvas.width=Math.ceil(innerWidth/2)
    canvas.height=Math.ceil(innerHeight/2)
    ctx.setTransform(.5,0,0,.5,0,0)
  }
  function paint(now) {
    frame=0
    ctx.clearRect(0,0,innerWidth+2,innerHeight+2)
    while(points.length && now-points[0].time>=lifetime) points.shift()
    if(!points.length) return
    for (let layer=0;layer<2;layer++){
      for (let i=0;i<points.length;i++){
        const p=points[i]
        const age=Math.max(0,(now-p.time)/lifetime)
        const tail = 1 - (points.length-1-i)/maxPoints
        const strength=(1-age)**1.45 * tail**1.4
        const radius=(layer?17:43)*p.size*(1+age*.14)
        ctx.globalAlpha=strength*(layer?1:.75)
        const offset=layer?-2:4
        ctx.drawImage(brushes[layer],p.x-scrollX-radius,p.y-scrollY-radius+offset,2*radius,2*radius)
      }
    }
    ctx.globalAlpha=1
    frame=requestAnimationFrame(paint)
  }
  function move(e) {
    if(motion.matches || e.pointerType!=='mouse' || e.buttons || document.querySelector('dialog[open]'))return
    const x=e.pageX,y=e.pageY,time=performance.now()
    const distance=last ? Math.hypot(x-last.x,y-last.y) : 0
    if(!last || time-last.time>175 || distance>250) {
      carry=0
      points.push({x,y,time,size:1})
    } else if(distance>0) {
      const speed=Math.min(1,distance/Math.max(5,time-last.time)/1.7)
      const size=last.size*.75+(.96+.17*speed)*.25
      // Resample by distance so a slow mouse doesn't leave dark puddles.
      for(let d=spacing-carry;d<=distance;d+=spacing){
        const f=d/distance
        points.push({x:last.x+(x-last.x)*f,y:last.y+(y-last.y)*f,time:last.time+(time-last.time)*f,size})
      }
      carry=(carry+distance)%spacing
    }
    if(points.length>maxPoints) points.splice(0,points.length-maxPoints)
    last={x,y,time,size:points.at(-1)?.size||1}
    if(!frame && points.length)frame=requestAnimationFrame(paint)
  }
  fit()
  window.addEventListener('pointermove',move,{passive:true})
  document.documentElement.addEventListener('pointerleave',()=>{last=null})
  window.addEventListener('resize',fit)
  window.addEventListener('blur',clear)
  document.addEventListener('visibilitychange',clear)
  motion.addEventListener('change',clear)
})()
