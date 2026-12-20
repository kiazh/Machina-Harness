const display = document.querySelector(".display");
const pointerMotion = matchMedia("(hover: hover) and (pointer: fine) and (prefers-reduced-motion: no-preference)");

display.addEventListener("pointermove", event => {
  if (!pointerMotion.matches || event.pointerType !== "mouse") return;

  const bounds = display.getBoundingClientRect();
  const x = (event.clientX - bounds.left) / bounds.width - 0.5;
  const y = (event.clientY - bounds.top) / bounds.height - 0.5;

  display.style.setProperty("--shift-x", `${x * 38}px`);
  display.style.setProperty("--shift-y", `${y * 22}px`);
  display.style.setProperty("--tilt", `${x * 10}deg`);
});

function resetMotion() {
  display.style.removeProperty("--shift-x");
  display.style.removeProperty("--shift-y");
  display.style.removeProperty("--tilt");
}

display.addEventListener("pointerleave", resetMotion);
pointerMotion.addEventListener("change", resetMotion);
