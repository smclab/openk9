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
import { useNavigate } from "react-router-dom";
import { CustomForm, useGenerateDocumentTypesMutation } from "./Function";
import { Section } from "./components/Sections/Connectors/ConfigureConnectors";
import { ConnectionData, PluginDriverRequestBody } from "./types";
import { defaultModal } from "./components/Sections/DataSource/ConfigureDatasource";
import { ChangeValueKey, Template } from "./components/Sections/DataSource/DynamicForm";
import { JsonConfigMismatch } from "./components/Sections/DataSource/jsonConfigMismatches";

type ModalState = typeof defaultModal;

export type HeaderType = {
  landingTabId: string;
  mode: string;
  navigate: ReturnType<typeof useNavigate>;
  datasourceId: string;
  generateDocumentTypes: ReturnType<typeof useGenerateDocumentTypesMutation>;
};

export type tabsPropsConstructor = {
  tabs: tabsType;
  activeTab: string;
  handleTabChange: (event: React.SyntheticEvent | null, newValue: string) => void;
  goToTab: (tab: string) => void;
  goBack: () => void;
  areaEnabled: Section;
  formValues: ConnectionData;
  getHealthInfo: (id: number) => Promise<void>;
  getHealthInfoWithoutId: () => Promise<void>;
  isView: boolean;
  setAreaEnabled: React.Dispatch<React.SetStateAction<Section>>;
  setFormValues: React.Dispatch<React.SetStateAction<ConnectionData>>;
  setShowDialog: React.Dispatch<React.SetStateAction<ModalState>>;
  requestBody: PluginDriverRequestBody;
  formCustom: CustomForm[] | undefined;
  setFormCustom: React.Dispatch<React.SetStateAction<CustomForm[] | undefined>>;
  datasourceId: string;
  dynamicTemplate: Template | null;
  changeValueTemplate: ChangeValueKey;
  dynamicFormJson: string | null;
  jsonConfigMismatches: JsonConfigMismatch[];
  loadingFormCustom: boolean;
  isRecap: boolean;
  handleDatasource: () => void;
  isCreated: boolean;
  setExtraFab: (fab: React.ReactNode | null) => void;
};

export type tabsType = (
  | {
      label: string;
      value: string;
      step: number;
      path: string;
      disabled: boolean;
    }
  | {
      label: string;
      value: string;
      path: string;
      step?: undefined;
      disabled?: undefined;
    }
)[];

