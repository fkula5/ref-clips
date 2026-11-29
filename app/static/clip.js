(function () {
  const select = document.getElementById("category-select");
  const label = document.getElementById("custom-label");
  if (select && label) {
    const input = label.querySelector("input");
    const sync = () => {
      const option = select.options[select.selectedIndex];
      const custom = !!option && option.dataset.custom === "1";
      label.classList.toggle("hidden", !custom);
      if (input) input.required = custom;
    };
    select.addEventListener("change", sync);
    sync();
  }

  // Clip without a match: the referee fields make no sense for "whole crew".
  const referee = document.getElementById("sc-referee");
  const radios = document.querySelectorAll('#sc-function input[name="function"]');
  if (referee && radios.length) {
    const sync = () => {
      const chosen = document.querySelector('#sc-function input[name="function"]:checked');
      referee.classList.toggle("hidden", !!chosen && chosen.value === "crew");
    };
    radios.forEach((radio) => radio.addEventListener("change", sync));
    sync();
  }
})();
