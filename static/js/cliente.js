/* Buscador de cliente para todo el sistema: mientras se escribe el nombre o el celular salen los que se parecen
   (clientes registrados y quienes ya vinieron). Al tocar uno se llenan nombre, celular y dirección.
   Uso: <input data-sugerir="/clientes/sugerir/?de=citas" data-nombre="#id_nombre" data-tel="#id_telefono" data-dir="#id_direccion">
   (data-dir es opcional). Si no está, se sigue escribiendo normal. */
(function () {
  function $(sel) { return sel ? document.querySelector(sel) : null; }

  function iniciar(inp) {
    if (inp.dataset.sugerirListo) return;
    inp.dataset.sugerirListo = "1";
    inp.setAttribute("autocomplete", "off");
    var envoltura = document.createElement("div");
    envoltura.className = "position-relative";
    inp.parentNode.insertBefore(envoltura, inp);
    envoltura.appendChild(inp);
    var caja = document.createElement("div");
    caja.className = "list-group shadow sugerencias d-none";
    caja.setAttribute("role", "listbox");
    envoltura.appendChild(caja);
    var t, pedido = 0, activo = -1, items = [];

    function cerrar() { caja.classList.add("d-none"); caja.innerHTML = ""; items = []; activo = -1; }
    function marcar(i) {
      items.forEach(function (b, k) { b.classList.toggle("active", k === i); });
      activo = i;
      if (items[i]) items[i].scrollIntoView({block: "nearest"});
    }
    function poner(el, valor) {  // lo elegido no vuelve a abrir sugerencias; los demás avisos del campo sí se enteran
      if (!el || !valor) return;
      el.value = valor;
      el.dataset.sugerirElegido = valor;
      el.dispatchEvent(new Event("input", {bubbles: true}));
    }
    function elegir(r) {
      cerrar();
      poner($(inp.dataset.nombre), r.n);
      poner($(inp.dataset.tel), r.tel);
      poner($(inp.dataset.dir), r.dir);
    }
    function mostrar(lista) {
      caja.innerHTML = "";
      items = lista.map(function (r) {
        var b = document.createElement("button");
        b.type = "button";
        b.className = "list-group-item list-group-item-action text-body py-2";
        b.setAttribute("role", "option");
        var n = document.createElement("div"); n.className = "fw-semibold"; n.textContent = r.n;
        var s = document.createElement("div"); s.className = "small text-body-secondary";
        s.textContent = [r.tel, r.pista, r.dir].filter(Boolean).join(" · ");
        b.appendChild(n); b.appendChild(s);
        b.addEventListener("mousedown", function (e) { e.preventDefault(); elegir(r); });
        caja.appendChild(b);
        return b;
      });
      caja.classList.toggle("d-none", !items.length);
      activo = -1;
    }
    inp.addEventListener("input", function () {
      clearTimeout(t);
      var q = inp.value.trim(), dig = q.replace(/\D/g, "");
      if (inp.value === inp.dataset.sugerirElegido || q.replace(/\s/g, "").length < 3 || (dig && dig === q.replace(/[\s+]/g, "") && dig.length < 4)) { cerrar(); return; }
      t = setTimeout(function () {
        var n = ++pedido, url = inp.dataset.sugerir;
        fetch(url + (url.indexOf("?") < 0 ? "?" : "&") + "q=" + encodeURIComponent(q), {credentials: "same-origin"})
          .then(function (r) { return r.ok ? r.json() : {resultados: []}; })
          .then(function (d) { if (n === pedido && document.activeElement === inp) mostrar(d.resultados || []); })
          .catch(function () {});
      }, 250);
    });
    inp.addEventListener("keydown", function (e) {
      if (!items.length) return;
      if (e.key === "ArrowDown") { e.preventDefault(); marcar(Math.min(activo + 1, items.length - 1)); }
      else if (e.key === "ArrowUp") { e.preventDefault(); marcar(Math.max(activo - 1, 0)); }
      else if (e.key === "Enter" && activo >= 0) { e.preventDefault(); items[activo].dispatchEvent(new MouseEvent("mousedown")); }
      else if (e.key === "Escape") { cerrar(); }
    });
    inp.addEventListener("blur", function () { setTimeout(cerrar, 150); });
  }

  function todos() { document.querySelectorAll("input[data-sugerir]").forEach(iniciar); }
  window.sugerirCliente = iniciar;
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", todos); else todos();
})();
