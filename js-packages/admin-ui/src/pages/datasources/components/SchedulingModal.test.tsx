/*
 * Copyright (c) 2020-present SMC Treviso s.r.l. All rights reserved.
 *
 * This program is free software: you can redistribute it and/or modify
 * it under the terms of the GNU Affero General Public License as published by
 * the Free Software Foundation, either version 3 of the License, or
 * (at your option) any later version.
 *
 * This program is distributed in the hope that it will be useful,
 * but WITHOUT ANY WARRANTY; without even the implied warranty of
 * MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
 * GNU Affero General Public License for more details.
 *
 * You should have received a copy of the GNU Affero General Public License
 * along with this program.  If not, see <http://www.gnu.org/licenses/>.
 */
import { fireEvent, render, screen } from "@testing-library/react";
import React from "react";
import { describe, expect, test, vi } from "vitest";
import { SchedulingDatasource, SchedulingModal } from "./SchedulingModal";

vi.mock("react-i18next", () => ({
  useTranslation: () => ({
    t: (key: string, options?: Record<string, unknown>) =>
      options ? `${key} ${Object.values(options).join(" ")}` : key,
  }),
}));

const datasource: SchedulingDatasource = {
  id: "7",
  name: "web",
  schedulable: true,
  scheduling: "0 */30 * ? * * *",
  reindexable: false,
  reindexing: "0 0 1 * * ?",
  purgeable: false,
  purging: "0 0 2 * * ?",
  purgeMaxAge: "2d",
};

function renderModal(saving = false) {
  const onSave = vi.fn();
  const onClose = vi.fn();
  render(<SchedulingModal datasource={datasource} saving={saving} onSave={onSave} onClose={onClose} />);
  return { onSave, onClose };
}

const saveButton = () => screen.getByRole("button", { name: "common.save" });

describe("SchedulingModal", () => {
  test("shows the current flags with their cron expressions and the purge max age", () => {
    renderModal();

    expect(screen.getByLabelText("pages.datasources.scheduling")).toBeChecked();
    expect(screen.getByLabelText("pages.datasources.reindexing")).not.toBeChecked();
    expect(screen.getByLabelText("pages.datasources.purging")).not.toBeChecked();
    expect(screen.getByText("0 */30 * ? * * *")).toBeInTheDocument();
    expect(screen.getByText("0 0 1 * * ?")).toBeInTheDocument();
    expect(screen.getByText("0 0 2 * * ?")).toBeInTheDocument();
    expect(screen.getByText("pages.datasources.scheduling-modal-max-purge-age 2d")).toBeInTheDocument();
  });

  test("keeps Save disabled until a flag changes", () => {
    renderModal();

    expect(saveButton()).toBeDisabled();
    fireEvent.click(screen.getByLabelText("pages.datasources.reindexing"));
    expect(saveButton()).toBeEnabled();
    fireEvent.click(screen.getByLabelText("pages.datasources.reindexing"));
    expect(saveButton()).toBeDisabled();
  });

  test("saves only the flags that changed", () => {
    const { onSave } = renderModal();

    fireEvent.click(screen.getByLabelText("pages.datasources.scheduling"));
    fireEvent.click(saveButton());

    expect(onSave).toHaveBeenCalledExactlyOnceWith({ schedulable: false });
  });

  test("names the dialog after the datasource", () => {
    renderModal();

    expect(screen.getByRole("dialog", { name: "pages.datasources.scheduling-modal-title web" })).toBeInTheDocument();
  });

  test("cannot be closed or changed while saving", () => {
    const { onClose } = renderModal(true);

    expect(screen.getByRole("button", { name: "common.cancel" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "common.close" })).toBeDisabled();
    expect(screen.getByLabelText("pages.datasources.scheduling")).toBeDisabled();
    fireEvent.keyDown(screen.getByRole("dialog"), { key: "Escape" });
    expect(onClose).not.toHaveBeenCalled();
  });

  test("Cancel closes without saving", () => {
    const { onSave, onClose } = renderModal();

    fireEvent.click(screen.getByLabelText("pages.datasources.purging"));
    fireEvent.click(screen.getByRole("button", { name: "common.cancel" }));

    expect(onClose).toHaveBeenCalledOnce();
    expect(onSave).not.toHaveBeenCalled();
  });
});
