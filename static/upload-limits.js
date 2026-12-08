"use strict";
const form = document.querySelector("[data-upload-form]");
if (form) {
  const mib = 1024 * 1024;
  const model = form.elements.models;
  const feedback = form.querySelector("[data-upload-feedback]");
  const max = Number(form.dataset.maxModel);
  const totalMax = Number(form.dataset.maxTotal);
  function check() {
    const files = Array.from(model.files);
    const total = files.reduce((sum,file) => sum+file.size,0);
    const over = files.find(file => file.size > max*mib);
    let error = "";
    if (files.length > 8) error = "Choose at most eight model files.";
    else if (over) error = over.name+" is larger than the "+max+" MB per-file limit.";
    else if (files.some(file => file.size === 0)) error = "One of the selected files is empty.";
    else if (total > totalMax*mib) error = "These files total "+(total/mib).toFixed(1)+" MB. The project limit is "+totalMax+" MB.";
    model.setCustomValidity(error);
    feedback.hidden = !files.length;
    feedback.classList.toggle("error",Boolean(error));
    feedback.textContent = error || ("Selected: "+files.length+" file"+(files.length===1?"":"s")+" · "+(total/mib).toFixed(1)+" of "+totalMax+" MB");
    return !error;
  }
  model.addEventListener("change",check);
  form.addEventListener("submit",event=>{if(!check()){event.preventDefault();form.reportValidity();}});
}
