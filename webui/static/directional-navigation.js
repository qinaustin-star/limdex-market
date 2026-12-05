/* Move keyboard focus between controls in their on-screen direction. */
(function(){
  "use strict";
  const directions = {
    ArrowLeft: [-1, 0], ArrowRight: [1, 0],
    ArrowUp: [0, -1], ArrowDown: [0, 1],
  };
  const selector = "button,a[href],input,select,textarea,summary,[tabindex]";

  function visible(element){
    if(element.tabIndex < 0 || element.matches(":disabled,[aria-disabled='true']") ||
       element.closest("[hidden],[inert]")) return false;
    const style = getComputedStyle(element);
    const rect = element.getBoundingClientRect();
    return style.visibility === "visible" && rect.width > 0 && rect.height > 0;
  }

  function navigationScope(){
    const dialogs = [...document.querySelectorAll(".modal-back.open")];
    const dialog = dialogs.at(-1);
    const root = dialog || document;
    return [...root.querySelectorAll(".ddsel-pop.open")].at(-1) || dialog || document;
  }

  document.addEventListener("keydown", event=>{
    const direction = directions[event.key];
    if(!direction || event.defaultPrevented || event.isComposing ||
       event.altKey || event.ctrlKey || event.metaKey || event.shiftKey) return;
    const current = document.activeElement;
    if(current.isContentEditable || current.closest(
      "input,textarea,select,[role='textbox'],[role='spinbutton'],[role='slider'],[role='combobox']"
    )) return;

    const scope = navigationScope();
    const controls = [...scope.querySelectorAll(selector)].filter(visible);
    let next;
    if(current === document.body || !scope.contains(current)){
      next = direction[0] + direction[1] > 0 ? controls[0] : controls.at(-1);
    }else{
      const origin = current.getBoundingClientRect();
      const horizontal = direction[0] !== 0;
      const sign = horizontal ? direction[0] : direction[1];
      const primary = horizontal ? ["left", "right"] : ["top", "bottom"];
      const cross = horizontal ? ["top", "bottom"] : ["left", "right"];
      const midpoint = (rect, axis)=>(rect[axis[0]] + rect[axis[1]]) / 2;
      let best = [Infinity, Infinity];
      for(const candidate of controls){
        if(candidate === current || candidate.contains(current)) continue;
        const rect = candidate.getBoundingClientRect();
        const forward = sign * (midpoint(rect, primary) - midpoint(origin, primary));
        if(forward <= 1) continue;
        const gap = Math.max(0, origin[cross[0]] - rect[cross[1]],
          rect[cross[0]] - origin[cross[1]]);
        const distance = forward + 2 * gap;
        const rank = [gap > 0 ? 1 : 0, distance];
        if(rank[0] < best[0] || (rank[0] === best[0] && rank[1] < best[1])){
          best = rank;
          next = candidate;
        }
      }
    }
    if(next){
      event.preventDefault();
      next.focus({preventScroll:true});
      next.scrollIntoView({block:"nearest", inline:"nearest"});
    }else if(scope !== document){
      event.preventDefault();
    }
  });
})();
