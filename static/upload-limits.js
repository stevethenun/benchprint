"use strict";
const form = document.querySelector("[data-upload-form]");
if (form) {
  const mib = 1024 * 1024;
  const model = form.elements.models;
  const photo = form.elements.photos;
  const feedback = form.querySelector("[data-upload-feedback]");
  const max = [Number(form.dataset.maxModel), Number(form.dataset.maxPhoto)];
  const totalMax = Number(form.dataset.maxTotal);
  function check() {
    model.setCustomValidity("");
    photo.setCustomValidity("");
    const selections = [Array.from(model.files), Array.from(photo.files)];
    const number = selections[0].length + selections[1].length;
    const total = selections.flat().reduce((sum,file) => sum+file.size,0);
    const errors = selections.map((files,i) => {
      if (files.length > (i ? 4 : 8)) return i ? "Choose at most four photos." : "Choose at most eight model files.";
      const over = files.find(file => file.size > max[i]*mib);
      if (over) return over.name+" is larger than the "+max[i]+" MB "+(i?"photo":"per-file")+" limit.";
      if (files.some(file => file.size === 0)) return "One of the selected files is empty.";
      return "";
    });
    const totalError = total > totalMax*mib ? "These files total "+(total/mib).toFixed(1)+" MB. The project limit is "+totalMax+" MB." : "";
    model.setCustomValidity(errors[0] || (!errors[1] ? totalError : ""));
    photo.setCustomValidity(errors[1]);
    const error = errors.find(Boolean) || totalError;
    feedback.hidden = !number;
    feedback.classList.toggle("error",Boolean(error));
    feedback.textContent = error || ("Selected: "+number+" file"+(number===1?"":"s")+" · "+(total/mib).toFixed(1)+" of "+totalMax+" MB");
    return !error;
  }
  model.addEventListener("change",check);
  photo.addEventListener("change",check);
  form.addEventListener("submit",event=>{if(!check()){event.preventDefault();form.reportValidity();}});
}
