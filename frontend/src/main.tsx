import { createRoot } from "react-dom/client";
import { Assistant } from "./Assistant";
import "./style.css";

const root = document.getElementById("react-assistant");
if (root) {
  const picker = document.querySelector<HTMLSelectElement>("#assistant-warehouse, #warehouse-picker");
  const options = Array.from(picker?.options ?? [])
    .filter(option => option.value)
    .map(option => ({ id: option.value, label: option.text }));
  createRoot(root).render(
    <Assistant compact={root.dataset.view === "dashboard"}
      warehouses={options} selected={picker?.value ?? ""} />
  );
}
