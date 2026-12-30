// Footer wardrobe. Rows share a fixed canvas, so no frame changes layout.
function initWardrobe(){
  const control=document.querySelector('.bye')
  const sheet=control.querySelector('.costume img')
  const status=document.getElementById('mili-look')
  const motionPref=window.matchMedia('(prefers-reduced-motion: reduce)')
  // Description, resting pose, original frame durations in milliseconds.
  const looks=[
    [tr('原味白壳，抬脚欢呼','Classic shell, cheering'), 4, [260, 125, 120, 160, 660]],
    [tr('四色星星，歪头好奇','Colorful stars, curious'), 4, [280, 130, 155, 180, 640]],
    [tr('糖果斜格，挥手打招呼','Candy stripes, waving'), 4, [200, 120, 120, 190, 200]],
    [tr('黑白波点，托腮思考','Polka dots, thinking'), 4, [220, 140, 150, 160, 600]],
    [tr('圣诞菱格，开心踏步','Holiday diamonds, marching'), 1, [150, 280, 150, 280, 150]],
    [tr('彩糖针，整理文件','Sprinkles, sorting papers'), 3, [150, 270, 150, 270, 150]],
    [tr('蜡笔星空，坐下小憩','Pastel stars, resting'), 4, [240, 290, 340, 420, 1050]],
    [tr('新年金浪，眨眨眼','Golden waves, blinking'), 0, [650, 250, 85, 110, 370]]
  ]
  // Alternate light and dark shells so even a quick tap is visible.
  const order=[0,3,2,4,1,5,6,7]
  let position=0, look=0, pending
  function showFrame(n){sheet.style.setProperty('--pose-x',(-20*n)+'%')}
  function settle(){
    clearTimeout(pending)
    showFrame(looks[look][1])
  }
  control.addEventListener('click',()=>{
    clearTimeout(pending)
    position=(position+1)%order.length
    look=order[position]
    const [description,hold,delays]=looks[look]
    sheet.style.setProperty('--look-y',(-100*look/looks.length)+'%')
    status.textContent=tr(`第 ${position+1} 套，共 ${looks.length} 套。`,`Outfit ${position+1} of ${looks.length}. `)+description
    if(motionPref.matches)return settle()
    function playFrame(n){
      showFrame(n)
      if(n<delays.length-1)pending=setTimeout(()=>playFrame(n+1),delays[n])
      else if(n!==hold)pending=setTimeout(settle,delays[n])
    }
    playFrame(0)
  })
  motionPref.addEventListener?.('change',settle)
}
initWardrobe()
