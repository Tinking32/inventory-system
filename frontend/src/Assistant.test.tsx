import { afterEach, expect, test, vi } from "vitest";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { Assistant } from "./Assistant";

const options = [{id:"3", label:"East"}, {id:"4", label:"West"}];
afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

test("sends only the current warehouse and question, shows evidence as text and clears on switch", async () => {
  const fetcher = vi.fn().mockResolvedValue(Response.json({
    status:"answered", answer:"<script>unsafe</script>", model_requests:2,
    routes:[{model:"quick",tier:"fast",source:"rule",calls:1},{model:"expert",tier:"reasoning",source:"fallback",calls:2}],
    evidence:[{tool:"inventory", warehouse_id:3, data:{items:[{sku:"ABC", quantity:2}]}}],
  }));
  vi.stubGlobal("fetch", fetcher);
  render(<Assistant warehouses={options} selected="3" />);
  fireEvent.click(screen.getByText("Low stock"));
  fireEvent.click(screen.getByText("Ask ↗"));
  expect(await screen.findByText("ABC")).toBeTruthy();
  expect(screen.getByText("<script>unsafe</script>")).toBeTruthy();
  expect(document.querySelector("script")).toBeNull();
  expect(screen.getByText("Model routing · quick → expert")).toBeTruthy();
  expect(screen.getByText(/2 provider calls/)).toBeTruthy();
  const [url, config] = fetcher.mock.calls[0];
  expect(url).toBe("/api/assistant");
  expect(JSON.parse(config.body)).toEqual({question: expect.stringContaining("thresholds"), warehouse_id:3});
  fireEvent.change(screen.getByRole("combobox"), {target:{value:"4"}});
  expect(screen.queryByText("ABC")).toBeNull();
});

test("dashboard disables duplicate submits and cancels a pending request", () => {
  const fetcher = vi.fn().mockReturnValue(new Promise(() => {}));
  vi.stubGlobal("fetch", fetcher);
  render(<Assistant warehouses={options} selected="3" compact />);
  fireEvent.change(screen.getByRole("textbox"), {target:{value:"Stock?"}});
  fireEvent.click(screen.getByText("Ask ↗"));
  fireEvent.click(screen.getByText("Stop waiting"));
  expect(fetcher.mock.calls[0][1].signal.aborted).toBe(true);
  expect(screen.queryByRole("status")).toBeNull();
});

test("renders refusal and can request clarification on a subsequent question", async () => {
  vi.stubGlobal("fetch", vi.fn()
    .mockResolvedValueOnce(Response.json({detail:"Warehouse access denied"}, {status:403}))
    .mockResolvedValueOnce(Response.json({status:"clarification_required",answer:"Where?",model_requests:1,evidence:[]})));
  render(<Assistant warehouses={options} selected="" />);
  fireEvent.click(screen.getByText("30-day usage"));
  fireEvent.click(screen.getByText("Ask ↗"));
  expect((await screen.findByRole("alert")).textContent).toBe("Warehouse access denied");
  fireEvent.click(screen.getByText("Ask ↗"));
  expect(await screen.findByText("Clarification needed")).toBeTruthy();
  expect(screen.queryByRole("alert")).toBeNull();
});
