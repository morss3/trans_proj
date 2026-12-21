for (const button of document.querySelectorAll("[data-segment-from]")) {
  button.addEventListener("click", () => {
    const form = button.form;
    form.elements.block_from.value = button.dataset.segmentFrom;
    form.elements.block_to.value = button.dataset.segmentTo;
    form.elements.block_from.focus();
  });
}
