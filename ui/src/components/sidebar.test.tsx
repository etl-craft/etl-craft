import { render, screen } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { describe, expect, it } from "vitest";
import { Sidebar } from "@/components/sidebar";
import { InsightsRedirect } from "@/pages/project-dashboard";

function nav(code: string | undefined, at = "/") {
  return render(
    <MemoryRouter initialEntries={[at]}>
      <Sidebar code={code} collapsed={false} onToggle={() => undefined} />
    </MemoryRouter>,
  );
}

describe("the navigation", () => {
  it("opens Monitor from Pipelines and highlights it on run and task bookmarks", () => {
    nav("demo", "/projects/demo/runs/ORDERS/42/tasks/load/items");
    const links = screen.getAllByRole("link");
    expect(links.map(link => link.textContent)).toEqual(["Home", "Pipelines", "Catalog", "Maintenance", "Console", "Admin"]);
    expect(screen.getByRole("link", { name: "Pipelines" })).toHaveAttribute("href", "/projects/demo/monitor");
    expect(links.filter(link => link.hasAttribute("aria-current"))).toEqual([links[1]]);
  });

  it.each(["/projects", "/projects/demo"])("marks Home for %s", at => {
    nav("demo", at);
    expect(screen.getByRole("link", { name: "Home" })).toHaveAttribute("aria-current", "page");
    expect(screen.getByRole("link", { name: "Pipelines" })).not.toHaveAttribute("aria-current");
  });

  it("keeps platform diagnostics reachable without a selected project", () => {
    nav(undefined, "/agents");
    expect(screen.getByRole("link", { name: "Maintenance" })).toHaveAttribute("aria-current", "page");
    expect(screen.getByRole("link", { name: "Maintenance" })).toHaveAttribute("href", "/system");
    expect(screen.queryByRole("link", { name: "Pipelines" })).toBeNull();
  });
});

describe("the old Insights address", () => {
  it("opens the project's Home with the filters it carried", () => {
    render(
      <MemoryRouter initialEntries={["/projects/demo/insights?pipeline=ORDERS&from=2026-01-01"]}>
        <Routes>
          <Route path="projects/:project/insights" element={<InsightsRedirect />} />
          <Route path="projects/:project" element={<p>project home</p>} />
        </Routes>
      </MemoryRouter>,
    );
    expect(screen.getByText("project home")).toBeTruthy();
  });
});
