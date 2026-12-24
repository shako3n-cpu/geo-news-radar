// Shows only the news of the chosen topic and source. Without a click, everything is visible.
"use strict";

const chosen = { topic: "all", source: "all" };

function hasSource(card) {
  return chosen.source === "all" || card.dataset.sources.split(" ").includes(chosen.source);
}

function update() {
  const largest = Math.max(...[...document.querySelectorAll(".topic")].map(
    (section) => section.querySelectorAll(".card").length));
  let total = 0;
  let visible = 0;

  for (const section of document.querySelectorAll(".topic")) {
    const number = section.dataset.topic;
    let count = 0;
    for (const card of section.querySelectorAll(".card")) {
      card.hidden = !hasSource(card);
      if (!card.hidden) count += 1;
    }
    section.hidden = count === 0 || (chosen.topic !== "all" && chosen.topic !== number);
    total += count;
    if (!section.hidden) visible += count;

    // The chart shows how many items the chosen source has in each topic.
    const row = document.querySelector(`[data-filter="topic"][data-value="${number}"]`);
    row.classList.toggle("no-items", count === 0);
    row.querySelector(".topic-count").textContent = count;
    row.querySelector("rect").setAttribute("width", `${(100 * count) / largest}%`);
  }
  document.querySelector('[data-value="all"] .topic-count').textContent = total;
  document.getElementById("nothing").hidden = visible > 0;
}

for (const button of document.querySelectorAll("[data-filter]")) {
  button.addEventListener("click", () => {
    const kind = button.dataset.filter;
    chosen[kind] = button.dataset.value;
    for (const other of document.querySelectorAll(`[data-filter="${kind}"]`)) {
      other.setAttribute("aria-pressed", String(other === button));
    }
    update();
  });
}
