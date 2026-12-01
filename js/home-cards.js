/*
 * Homepage: fill the lower card sections with random picks from blog.html's sections, a new mix on each visit.
 * Each section on index.html says which blog cards it draws from (data-pool); each card in it is a slot (data-card),
 * and data-part marks what to fill: link, title, kicker, desc, author, img (an <img>), bg (a background image).
 * Without JavaScript, or if blog.html can't be read, the cards written into index.html stay as they are.
 */
(function () {
  const sections = document.querySelectorAll("[data-pool]");
  if (!sections.length || !window.fetch || !window.DOMParser) return;

  // Which blog cards each pool takes
  const POOLS = {
    posts: c => c.section === "posts",
    dataviz: c => c.kicker.toLowerCase() === "data viz",
    litcrit: c => c.section === "books" && c.kicker === "Lit Crit",
    culture: c => (c.section === "books" && c.kicker !== "Lit Crit") || c.section === "fun",
    code: c => c.section === "code"
  };
  // The small pools are filled first, so the big ones can't use up their cards
  const ORDER = ["litcrit", "dataviz", "culture", "code", "posts"];

  function readCards(doc) {
    const cards = [];
    let section = null;
    doc.querySelectorAll("h2.header[id], article.card").forEach(el => {
      if (el.tagName === "H2") { section = el.id; return; }
      const link = el.querySelector(".card-footer a[href]");
      const img = el.querySelector(".card-image img");
      if (!link || !img) return;
      const desc = el.querySelector(".card-content h3 + p");
      cards.push({
        section,
        href: link.getAttribute("href"),
        src: img.getAttribute("src"),
        alt: img.getAttribute("alt") || "",
        width: img.getAttribute("width"),
        height: img.getAttribute("height"),
        kicker: (el.querySelector(".kicker") || {}).textContent?.trim() || "",
        title: (el.querySelector("h3") || {}).textContent?.trim() || "",
        desc: desc ? desc.innerHTML.trim() : "",
        author: el.dataset.author || ""
      });
    });
    return cards;
  }

  function shuffle(list) {
    for (let i = list.length - 1; i > 0; i--) {
      const j = Math.floor(Math.random() * (i + 1));
      [list[i], list[j]] = [list[j], list[i]];
    }
    return list;
  }

  function fill(slot, card) {
    const parts = [slot, ...slot.querySelectorAll("[data-part]")].filter(el => el.dataset.part);
    parts.forEach(el => el.dataset.part.split(" ").forEach(part => {
      if (part === "link") el.setAttribute("href", card.href);
      else if (part === "title") el.textContent = card.title;
      else if (part === "kicker") {
        el.textContent = card.kicker;
        if (el.hasAttribute("data-hover")) el.setAttribute("data-hover", card.kicker);
      }
      else if (part === "desc") { el.innerHTML = card.desc; el.hidden = !card.desc; }
      else if (part === "author") {
        el.textContent = card.author;
        (el.closest(".lit-crit-meta") || el).hidden = !card.author;
      }
      else if (part === "img") {
        el.src = card.src;
        // images beside a visible title stay decorative (alt="" aria-hidden)
        if (!el.hasAttribute("aria-hidden")) el.alt = card.alt;
        ["width", "height"].forEach(a => card[a] ? el.setAttribute(a, card[a]) : el.removeAttribute(a));
      }
      else if (part === "bg") el.style.backgroundImage = `url("${card.src}")`;
    }));
  }

  fetch("blog.html")
    .then(r => (r.ok ? r.text() : Promise.reject(r.status)))
    .then(html => {
      const cards = readCards(new DOMParser().parseFromString(html, "text/html"));
      // Posts already linked from the fixed parts of the page aren't picked again
      const used = new Set([...document.querySelectorAll("a[href]")]
        .filter(a => !a.closest("[data-pool]"))
        .map(a => a.getAttribute("href")));
      [...sections]
        .sort((a, b) => ORDER.indexOf(a.dataset.pool) - ORDER.indexOf(b.dataset.pool))
        .forEach(section => {
          const test = POOLS[section.dataset.pool];
          const slots = section.querySelectorAll("[data-card]");
          if (!test || !slots.length) return;
          const picks = shuffle(cards.filter(c => test(c) && !used.has(c.href))).slice(0, slots.length);
          if (picks.length < slots.length) return; // too few to go round: keep this section as written
          picks.forEach((card, i) => { used.add(card.href); fill(slots[i], card); });
        });
    })
    .catch(() => { /* keep the cards as written */ });
})();
