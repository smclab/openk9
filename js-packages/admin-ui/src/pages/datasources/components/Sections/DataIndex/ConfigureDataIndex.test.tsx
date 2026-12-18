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
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import React from "react";
import { beforeEach, describe, expect, test, vi } from "vitest";
import DataIndexFormsource from "./ConfigureDataIndex";

type CodeInputProps = {
  label: string;
  value: string;
  onChange: (value: string) => void;
  readonly?: boolean;
  validationMessages: string[];
};

// the Form barrel never finishes loading in Vitest: a textarea stands in for the code editor,
// reporting every keystroke where the real one reports on blur
vi.mock("@components/Form", () => ({
  CodeInput: ({ label, value, onChange, readonly, validationMessages }: CodeInputProps) => (
    <div>
      <textarea aria-label={label} value={value} readOnly={readonly} onChange={(e) => onChange(e.target.value)} />
      {validationMessages.map((message) => (
        <p key={message}>{message}</p>
      ))}
    </div>
  ),
  NumberInput: () => null,
}));
vi.mock("@components/Form/Select/AutocompleteDropdown", () => ({
  AutocompleteDropdown: () => null,
  AutocompleteDropdownWithOptions: () => null,
}));
vi.mock("@components/Form/Select/OrderedAutocompleteSelect", () => ({ OrderedAutocompleteSelect: () => null }));
vi.mock("@pages/SuggestionCategories", () => ({ useOptions: () => ({ docTypesQuery: {} }) }));
vi.mock("../../../../../utils/RelationOneToOne", () => ({ useDocTypeOptions: () => ({}) }));
vi.mock("react-i18next", () => ({ useTranslation: () => ({ t: (key: string) => key.split(".").pop() }) }));

const getSettings = vi.fn();
const getMappings = vi.fn();
const restClient = {
  pluginDriverResource: {
    getApiDatasourcePluginDriversDocumentTypes: async () => ({
      docTypes: [
        { docTypeId: 1, name: "web", selected: false },
        { docTypeId: 2, name: "file", selected: true },
      ],
    }),
  },
  dataIndexResource: {
    postApiDatasourceV1DataIndexGetSettingsFromDocTypes: getSettings,
    postApiDatasourceV1DataIndexGetMappingsFromDocTypes: getMappings,
  },
};
vi.mock("@components/queryClient", () => ({ useRestClient: () => restClient }));

type DocType = { id: string; name: string };

/** Holds the state the datasource wizard keeps for the step. */
function Step({ goToTab, initialSettings = "{}" }: { goToTab: (tab: string) => void; initialSettings?: string }) {
  const [docTypes, setDocTypes] = React.useState<DocType[]>([]);
  const [settings, setSettings] = React.useState(initialSettings);

  return (
    <DataIndexFormsource
      resetDataIndex={() => {}}
      isDisabled={false}
      isCreated
      defaultDataIndex={setDocTypes}
      goToTab={goToTab}
      id="43"
      microForm={{ name: "index", description: "", knnIndex: false, docTypeId: [], settings }}
      setDataIndexForm={({ key, value }) => {
        if (key === "settings") setSettings(String(value));
      }}
      dataIndixes={docTypes}
      changeDataIndex={({ dataIndex }) =>
        setDocTypes((current) =>
          current.some((docType) => docType.id === dataIndex.id)
            ? current.filter((docType) => docType.id !== dataIndex.id)
            : [...current, dataIndex],
        )
      }
      extraParamsDataIndex={{ knnIndex: false }}
      changeExtraParamsDataIndex={() => {}}
    />
  );
}

function renderStep(props: React.ComponentProps<typeof Step>) {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={queryClient}>
      <Step {...props} />
    </QueryClientProvider>,
  );
}

describe("DataIndexFormsource settings and mappings", () => {
  beforeEach(() => {
    // jsdom does not lay out, so it has no scrolling
    Element.prototype.scrollIntoView = vi.fn();
    getSettings.mockReset();
    getMappings.mockReset();
    getSettings.mockImplementation(async ({ docTypeIds }: { docTypeIds: number[] }) => ({ derivedFrom: docTypeIds }));
    getMappings.mockImplementation(async ({ docTypeIds }: { docTypeIds: number[] }) => ({ mappedFrom: docTypeIds }));
  });

  test("shows what the selected document types derive and follows the selection", async () => {
    renderStep({ goToTab: vi.fn() });

    await waitFor(() =>
      expect(screen.getByLabelText("derived-settings")).toHaveValue('{\n  "derivedFrom": [\n    2\n  ]\n}'),
    );
    expect(screen.getByLabelText("derived-mappings")).toHaveValue('{\n  "mappedFrom": [\n    2\n  ]\n}');

    // select "web" as well: the ids go out sorted, whatever the order of selection
    fireEvent.click(screen.getAllByRole("checkbox")[0]);

    await waitFor(() => expect(getSettings).toHaveBeenLastCalledWith({ docTypeIds: [1, 2] }));
    expect(getMappings).toHaveBeenLastCalledWith({ docTypeIds: [1, 2] });
    await waitFor(() =>
      expect(screen.getByLabelText("derived-settings")).toHaveValue('{\n  "derivedFrom": [\n    1,\n    2\n  ]\n}'),
    );
  });

  test("asks for a document type before deriving anything", async () => {
    renderStep({ goToTab: vi.fn() });
    await waitFor(() => expect(getSettings).toHaveBeenCalled());

    // deselect "file", the only one selected
    fireEvent.click(screen.getAllByRole("checkbox")[1]);

    expect(await screen.findAllByText("choose-doc-types")).toHaveLength(2);
    expect(getSettings).toHaveBeenCalledTimes(1);
  });

  test("does not go to the recap while the custom settings are not a JSON object", async () => {
    const goToTab = vi.fn();
    renderStep({ goToTab });
    const customSettings = await screen.findByLabelText("custom-settings");

    fireEvent.change(customSettings, { target: { value: '["index.number_of_replicas"]' } });
    fireEvent.click(screen.getByRole("button", { name: "recap" }));

    expect(goToTab).not.toHaveBeenCalled();
    expect(screen.getByText("invalid-custom-settings")).toBeInTheDocument();

    fireEvent.change(customSettings, { target: { value: '{"index.number_of_replicas": 0}' } });
    expect(screen.queryByText("invalid-custom-settings")).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "recap" }));
    expect(goToTab).toHaveBeenCalledWith("recap");
  });

  test("goes to the recap with the custom settings left empty", async () => {
    const goToTab = vi.fn();
    renderStep({ goToTab });

    fireEvent.click(await screen.findByRole("button", { name: "recap" }));

    expect(goToTab).toHaveBeenCalledWith("recap");
  });
});
