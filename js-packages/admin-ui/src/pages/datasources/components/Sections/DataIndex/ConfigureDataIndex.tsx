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
import { CodeInput, NumberInput } from "@components/Form";
import { AutocompleteDropdown, AutocompleteDropdownWithOptions } from "@components/Form/Select/AutocompleteDropdown";
import { OrderedAutocompleteSelect } from "@components/Form/Select/OrderedAutocompleteSelect";
import { useRestClient } from "@components/queryClient";
import {
  Box,
  Button,
  Checkbox,
  FormControl,
  FormControlLabel,
  Table as MuiTable,
  Paper,
  TableBody,
  TableCell,
  TableContainer,
  TableHead,
  TableRow,
  TextField,
  Typography,
} from "@mui/material";
import { useOptions } from "@pages/SuggestionCategories";
import { useQuery } from "@tanstack/react-query";
import { PluginDriverDocType } from "openapi-generated";
import React, { useEffect, useState } from "react";
import { useDocTypeOptions } from "../../../../../utils/RelationOneToOne";
import { ChunkType } from "../../../../../graphql-generated";
import { useTranslation } from "react-i18next";
import { parseCustomSettings } from "./customSettings";

interface DefaultDataIndex {
  id: string;
  name: string;
}

interface MicroForm {
  name: string;
  description: string;
  knnIndex: boolean;
  docTypeId: number[];
  settings: string;
}

interface DataIndex {
  id?: string | null;
  name?: string | null;
}

interface ChangeDataIndexParams {
  dataIndex: {
    id: string;
    name: string;
  };
}

interface SetDataIndexFormParams {
  key: "name" | "description" | "settings";
  value: string | boolean;
}

type DataIndexFormsourceProps = {
  resetDataIndex: () => void;
  isDisabled: boolean;
  isCreated: boolean;
  defaultDataIndex: (data: DefaultDataIndex[]) => void;
  goToTab: (tab: string) => void;
  id: string;
  microForm: MicroForm;
  setDataIndexForm: (params: SetDataIndexFormParams) => void;
  dataIndixes: DataIndex[] | null | undefined;
  changeDataIndex: (params: ChangeDataIndexParams) => void;
  extraParamsDataIndex: {
    knnIndex?: boolean | null | undefined;
    chunkType?: ChunkType | null | undefined;
    chunkWindowSize?: number | null | undefined;
    embeddingJsonConfig?: string | null | undefined;
    embeddingDocTypeFieldId?: { id: string; name: string } | null | undefined;
    chunkHeaderFields?: { id: string; name: string }[];
  };
  changeExtraParamsDataIndex: (
    key:
      | "knnIndex"
      | "chunkType"
      | "chunkWindowSize"
      | "embeddingJsonConfig"
      | "embeddingDocTypeFieldId"
      | "chunkHeaderFields"
      | "docTypeIds",
    value: string | number | boolean | number[] | { id: string; name: string } | { id: string; name: string }[] | null,
  ) => void;
};

/** Riga della tabella document types, costruita dalla risposta REST del plugin driver. */
type DocumentTypeRow = { node: { id: string; name: string; selected?: boolean } };

export default function DataIndexFormsource({
  isDisabled,
  setDataIndexForm,
  dataIndixes,
  changeDataIndex,
  id,
  microForm,
  isCreated,
  goToTab,
  defaultDataIndex,
  extraParamsDataIndex,
  changeExtraParamsDataIndex,
}: DataIndexFormsourceProps) {
  const { t } = useTranslation();
  const restClient = useRestClient();
  const [documentTypes, setDocumentTypes] = useState<DocumentTypeRow[]>([]);
  const [isLoading, setIsLoading] = useState(true);
  const [nameError, setNameError] = useState(false);
  const { docTypesQuery } = useOptions();
  const [customSettingsError, setCustomSettingsError] = useState(false);
  // sorted, so the same selection in another order reuses the same query
  const selectedDocTypeIds = (dataIndixes ?? [])
    .map((docType) => Number(docType.id))
    .filter((docTypeId) => Number.isFinite(docTypeId))
    .sort((a, b) => a - b);
  const hasDocTypes = selectedDocTypeIds.length > 0;
  const derivedSettingsQuery = useQuery({
    queryKey: ["data-index-settings-from-doc-types", selectedDocTypeIds],
    queryFn: () =>
      restClient.dataIndexResource.postApiDatasourceV1DataIndexGetSettingsFromDocTypes({
        docTypeIds: selectedDocTypeIds,
      }),
    enabled: hasDocTypes,
  });
  const derivedMappingsQuery = useQuery({
    queryKey: ["data-index-mappings-from-doc-types", selectedDocTypeIds],
    queryFn: () =>
      restClient.dataIndexResource.postApiDatasourceV1DataIndexGetMappingsFromDocTypes({
        docTypeIds: selectedDocTypeIds,
      }),
    enabled: hasDocTypes,
  });
  const customSettingsInvalid = parseCustomSettings(microForm.settings).kind === "invalid";

  React.useEffect(() => {
    const checkedIds = documentTypes
      .filter((item) => isCheckboxChecked(item.node.id))
      .map((item) => Number(item.node.id));
    changeExtraParamsDataIndex("docTypeIds", checkedIds);
  }, [documentTypes, dataIndixes]);

  useEffect(() => {
    let isMounted = true;

    const fetchDocumentTypes = async () => {
      try {
        const response = await restClient.pluginDriverResource.getApiDatasourcePluginDriversDocumentTypes(Number(id));
        if (isMounted) {
          const constructData = response?.docTypes?.map((item: PluginDriverDocType) => {
            return {
              node: {
                id: String(item.docTypeId || ""),
                name: item.name || "",
                selected: item?.selected,
              },
            };
          });
          setDocumentTypes(constructData || []);

          const defaultSelected = constructData
            ?.filter((item) => item.node.selected)
            .map((item) => ({ id: item.node.id, name: item.node.name }));
          if (defaultSelected) {
            defaultDataIndex(defaultSelected);
          }

          setIsLoading(false);
        }
      } catch (error) {
        if (isMounted) {
          setIsLoading(false);
        }
      }
    };

    fetchDocumentTypes();

    return () => {
      isMounted = false;
    };
  }, [id, restClient]);

  const isCheckboxChecked = (id: string) => {
    return dataIndixes?.some((it) => it.id === id);
  };

  const loadMoreOptions = async (): Promise<{ value: string; label: string }[]> => {
    if (!docTypesQuery.data?.docTypeFields?.pageInfo?.hasNextPage) return [];

    try {
      const response = await docTypesQuery.fetchMore({
        variables: {
          after: docTypesQuery.data.docTypeFields.pageInfo.endCursor,
        },
      });

      const newEdges = response.data?.docTypeFields?.edges || [];
      const newPageInfo = response.data?.docTypeFields?.pageInfo;

      if (!newEdges.length || !newPageInfo) {
        console.warn("No new data fetched or pageInfo is missing.");
        return [];
      }

      docTypesQuery.updateQuery((prev) => ({
        ...prev,
        docTypeFields: {
          ...prev.docTypeFields,
          edges: [...(prev.docTypeFields?.edges || []), ...newEdges],
          pageInfo: newPageInfo,
        },
      }));

      return newEdges
        .map((item) => ({
          value: item?.node?.id || "",
          label: item?.node?.name || "",
        }))
        .filter((option) => option.value && option.label);
    } catch (error) {
      console.error("Error loading more options:", error);
      return [];
    }
  };

  return (
    <div>
      {isLoading && t("common.loading")}
      {!isLoading && (
        <FormControl>
          <div>
            <FormControl fullWidth margin="normal">
              <Box sx={{ marginBottom: 1 }}>
                <Typography variant="subtitle1" component="label" htmlFor={"name-create-data-index"}>
                  {t("common.name")}
                </Typography>
              </Box>
              <TextField
                placeholder={t("pages.datasources.data-index-section.insert-text-here")}
                id="name-create-data-index"
                disabled={isDisabled}
                value={microForm.name || ""}
                error={nameError && !microForm.name?.trim()}
                helperText={nameError && !microForm.name?.trim() ? t("common.name-is-required") : ""}
                onChange={(e) => {
                  setDataIndexForm({ key: "name", value: e.target.value });
                  if (e.target.value.trim()) {
                    setNameError(false);
                  }
                }}
              />
              <Box sx={{ marginBottom: 1 }}>
                <Typography variant="subtitle1" component="label" htmlFor={"description-create-data-index"}>
                  {t("common.description")}
                </Typography>
              </Box>
              <TextField
                placeholder={t("pages.datasources.data-index-section.insert-description-here")}
                id="description-create-data-index"
                disabled={isDisabled}
                value={microForm.description || ""}
                onChange={(e) => {
                  setDataIndexForm({ key: "description", value: e.target.value });
                }}
              />
            </FormControl>
            <FormControl fullWidth margin="normal">
              <Box sx={{ marginBottom: 1 }}>
                <Typography variant="subtitle1" component="label">
                  {t("fields.associate-datasource")}
                </Typography>
              </Box>
              <TableContainer component={Paper} sx={{ width: "70vw" }}>
                <MuiTable>
                  <TableHead>
                    <TableRow>
                      <TableCell></TableCell>
                      <TableCell>{t("common.name")}</TableCell>
                    </TableRow>
                  </TableHead>
                  <TableBody>
                    {documentTypes?.map((item) => (
                      <TableRow key={item?.node?.id}>
                        <TableCell>
                          <FormControlLabel
                            control={
                              <Checkbox
                                checked={isCheckboxChecked(item?.node?.id || "")}
                                disabled={isDisabled}
                                onChange={() => {
                                  changeDataIndex({ dataIndex: { id: item?.node?.id || "", name: item?.node.name } });
                                }}
                              />
                            }
                            label=""
                          />
                        </TableCell>
                        <TableCell>{item?.node?.name}</TableCell>
                      </TableRow>
                    ))}
                  </TableBody>
                </MuiTable>
              </TableContainer>
              <FormControlLabel
                control={
                  <Checkbox
                    checked={extraParamsDataIndex.knnIndex || false}
                    disabled={isDisabled}
                    onChange={(e) => {
                      changeExtraParamsDataIndex("knnIndex", e.target.checked);
                      if (!e.target.checked) {
                        changeExtraParamsDataIndex("chunkType", null);
                        changeExtraParamsDataIndex("chunkWindowSize", null);
                        changeExtraParamsDataIndex("embeddingJsonConfig", null);
                        changeExtraParamsDataIndex("embeddingDocTypeFieldId", null);
                        changeExtraParamsDataIndex("chunkHeaderFields", []);
                      }
                    }}
                  />
                }
                label={t("pages.datasources.data-index-section.enable-knn-index")}
              />
              {extraParamsDataIndex.knnIndex === true && (
                <>
                  <Box sx={{ marginBottom: 1 }}>
                    <AutocompleteDropdownWithOptions
                      label={t("pages.datasources.data-index-section.chunk-type")}
                      allowClear={false}
                      disabled={isDisabled}
                      optionsDefault={Object.entries(ChunkType)
                        .filter(([key]) => key !== "Unrecognized")
                        .map(([label, value]) => ({ value, label }))}
                      value={(() => {
                        const current = extraParamsDataIndex.chunkType || ChunkType.ChunkTypeCharacterTextSplitter;
                        const match = Object.entries(ChunkType).find(([, value]) => value === current);
                        return { id: current, name: match?.[0] || current };
                      })()}
                      onChange={(val) => changeExtraParamsDataIndex("chunkType", val.id)}
                    />
                  </Box>
                  <NumberInput
                    disabled={isDisabled}
                    value={extraParamsDataIndex.chunkWindowSize || 0}
                    onChange={(e) => {
                      changeExtraParamsDataIndex("chunkWindowSize", Number(e));
                    }}
                    id="chunk-window-size"
                    label={t("pages.datasources.data-index-section.chunk-window-size")}
                    validationMessages={[]}
                  />
                  <CodeInput
                    disabled={isDisabled}
                    readonly={isDisabled}
                    language="json"
                    value={extraParamsDataIndex.embeddingJsonConfig || ""}
                    onChange={(e) => {
                      changeExtraParamsDataIndex("embeddingJsonConfig", e);
                    }}
                    id="embedding-json-config"
                    label={t("pages.datasources.data-index-section.embedding-json-config")}
                    validationMessages={[]}
                  />
                  <AutocompleteDropdown
                    label={t("pages.datasources.data-index-section.doc-type-field")}
                    onChange={(val) =>
                      changeExtraParamsDataIndex("embeddingDocTypeFieldId", { id: val.id, name: val.name })
                    }
                    value={
                      !extraParamsDataIndex?.embeddingDocTypeFieldId?.id
                        ? undefined
                        : {
                            id: extraParamsDataIndex.embeddingDocTypeFieldId?.id ?? "",
                            name: extraParamsDataIndex.embeddingDocTypeFieldId?.name ?? "",
                          }
                    }
                    onClear={() => changeExtraParamsDataIndex("embeddingDocTypeFieldId", null)}
                    disabled={isDisabled}
                    useOptions={useDocTypeOptions}
                  />
                  <OrderedAutocompleteSelect
                    label={t("pages.data-indices.chunk-header-fields")}
                    description={t("pages.data-indices.chunk-header-fields-description")}
                    addLabel={t("pages.data-indices.chunk-header-fields-add")}
                    removeLabel={t("pages.data-indices.chunk-header-fields-remove")}
                    emptyLabel={t("pages.data-indices.chunk-header-fields-empty")}
                    value={extraParamsDataIndex.chunkHeaderFields || []}
                    onChange={(fields) => changeExtraParamsDataIndex("chunkHeaderFields", fields)}
                    useOptions={useDocTypeOptions}
                    disabled={isDisabled}
                  />
                </>
              )}
            </FormControl>
          </div>
        </FormControl>
      )}
      {/* outside the FormControl above, which takes the width of its content: the editors would widen it past the page */}
      {!isLoading && (
        <Box sx={{ marginTop: 3, display: "flex", flexDirection: "column", gap: 2 }}>
          <Typography variant="h6">{t("pages.datasources.data-index-section.settings-and-mappings")}</Typography>
          <Box id="custom-settings-create-data-index">
            <CodeInput
              id="custom-settings-code-input"
              readonly={isDisabled}
              disabled={isDisabled}
              label={t("pages.data-indices.custom-settings")}
              value={microForm.settings}
              onChange={(value) => {
                setDataIndexForm({ key: "settings", value });
                if (parseCustomSettings(value).kind !== "invalid") setCustomSettingsError(false);
              }}
              language="json"
              validationMessages={
                customSettingsError && customSettingsInvalid
                  ? [t("pages.datasources.data-index-section.invalid-custom-settings")]
                  : []
              }
              height="300px"
              description={t("pages.datasources.data-index-section.custom-settings-description")}
            />
          </Box>
          <DerivedJson
            id="derived-settings-code-input"
            label={t("pages.datasources.data-index-section.derived-settings")}
            description={t("pages.datasources.data-index-section.derived-settings-description")}
            hasDocTypes={hasDocTypes}
            query={derivedSettingsQuery}
            errorMessage={t("pages.data-indices.settings-fetch-error")}
          />
          <DerivedJson
            id="derived-mappings-code-input"
            label={t("pages.datasources.data-index-section.derived-mappings")}
            description={t("pages.datasources.data-index-section.derived-mappings-description")}
            hasDocTypes={hasDocTypes}
            query={derivedMappingsQuery}
            errorMessage={t("pages.data-indices.mappings-fetch-error")}
          />
        </Box>
      )}
      <Box
        sx={{
          marginBlock: "10px",
          display: "flex",
          justifyContent: "space-between",
          marginBottom: "80px",
        }}
      >
        <Button
          variant="contained"
          color="secondary"
          aria-label={t("common.back")}
          onClick={() => {
            goToTab("pipeline");
          }}
        >
          {t("common.back")}
        </Button>
        <Button
          variant="contained"
          aria-label={t("common.recap")}
          onClick={() => {
            if (isCreated) {
              if (!microForm.name?.trim()) {
                setNameError(true);
                document.getElementById("name-create-data-index")?.scrollIntoView({ behavior: "smooth", block: "center" });
                document.getElementById("name-create-data-index")?.focus();
                return;
              }
              if (customSettingsInvalid) {
                setCustomSettingsError(true);
                document
                  .getElementById("custom-settings-create-data-index")
                  ?.scrollIntoView({ behavior: "smooth", block: "center" });
                return;
              }
              goToTab("recap");
            }
          }}
        >
          {t("common.recap")}
        </Button>
      </Box>
    </div>
  );
}

/** A read-only preview of what the selected document types derive, as the Data Index section shows it. */
function DerivedJson({
  id,
  label,
  description,
  hasDocTypes,
  query,
  errorMessage,
}: {
  id: string;
  label: string;
  description: string;
  hasDocTypes: boolean;
  query: { data: unknown; isError: boolean };
  errorMessage: string;
}) {
  const { t } = useTranslation();

  // data from an earlier answer stays on screen even if a later refetch fails
  const hasData = hasDocTypes && query.data !== undefined;
  const status = !hasDocTypes
    ? t("pages.datasources.data-index-section.choose-doc-types")
    : hasData
      ? null
      : query.isError
        ? errorMessage
        : t("common.loading");

  return (
    <Box>
      <CodeInput
        id={id}
        readonly
        disabled={false}
        label={label}
        value={hasData ? JSON.stringify(query.data, null, 2) : ""}
        onChange={() => {}}
        language="json"
        validationMessages={[]}
        height="300px"
        description={description}
      />
      {status !== null && (
        <Typography variant="body2" color={hasDocTypes && query.isError ? "error" : "text.secondary"} role="status">
          {status}
        </Typography>
      )}
    </Box>
  );
}
