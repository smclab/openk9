import React from "react";
import ReactDOM from "react-dom/client";
import { QueryClient, QueryClientProvider } from "react-query";
import * as RestApi from "../components/client";
import {
  OpenK9Client,
  SearchToken,
  OpenK9ClientContext,
} from "../components/client";
import * as RendererComponents from "../renderer-components";
import { Main, QueryState } from "./Main";
import { ResultsDisplayMode } from "../components/ResultList";
import { Tab } from "../components/Tabs";
import { Options } from "../components/Select";
import { RangeProvider } from "../components/useRange";
import { IncludeObscuredContext } from "../components/useIncludeObscured";
import { TypeAllFilters } from "../components/AllFiltersConfigurable";

export const rendererComponents = RendererComponents;

export class OpenK9 {
  static dependencies = {
    React,
    ReactDOM,
    RestApi,
    SearchFrontend: {
      OpenK9,
      rendererComponents,
    },
  };

  private configuration: Configuration;
  /**
   * rest client instance used by this ui
   * @see {@link OpenK9Client} from **@openk9/rest-api** package
   */
  readonly client;
  private root;
  private queryClient;
  private queryAnalysisWarned = false;

  constructor(configuration: Partial<Configuration> = {}) {
    this.warnIfQueryAnalysis(configuration);
    this.configuration = { ...defaultConfiguration, ...configuration };
    this.root = ReactDOM.createRoot(this.getRootElement());
    this.queryClient = new QueryClient({
      defaultOptions: {
        queries: {
          refetchOnWindowFocus: false,
          notifyOnChangeProps: ["data", "error"], // for better performance
        },
      },
    });
    this.client = OpenK9Client({
      onAuthenticated: () => {
        this.queryClient.invalidateQueries();
      },
      tenant: this.configuration.tenant ?? "",
      useOAuth2: this.configuration.useOAuth2,
      requireLogin: this.configuration.requireLogin,
      waitForToken: this.configuration.waitForToken,
      callback: this.configuration.callbackClient,
    });
    this.render();
  }

  /** returns current configuration */
  getConfiguration() {
    return { ...this.configuration };
  }

  /**
   * updates configuration with provided fields
   *
   * also accepts a function that produces an object with fields to update
   */
  updateConfiguration: ConfigurationUpdateFunction = (configuration) => {
    // a function receives the whole configuration, defaults included:
    // only an object tells that the site set useQueryAnalysis
    if (typeof configuration !== "function") {
      this.warnIfQueryAnalysis(configuration);
    }
    this.applyConfiguration(configuration);
  };

  // a site in plain JavaScript may pass null, which the spread used to ignore
  private warnIfQueryAnalysis(configuration: Partial<Configuration> | null) {
    if (!this.queryAnalysisWarned && configuration?.useQueryAnalysis === true) {
      this.queryAnalysisWarned = true;
      console.warn(
        "OpenK9: useQueryAnalysis is deprecated and the Query Analysis will be removed. " +
          "Use autocompleteEnabled with an Autocomplete associated to the bucket.",
      );
    }
  }

  // the updates of the ui itself carry the whole configuration, defaults included
  private applyConfiguration: ConfigurationUpdateFunction = (configuration) => {
    if (typeof configuration === "function") {
      this.configuration = {
        ...this.configuration,
        ...configuration(this.configuration),
      };
    } else {
      this.configuration = { ...this.configuration, ...configuration };
    }
    this.notify("configurationChange", this.configuration);
    this.render();
  };

  private render() {
    if (this.configuration.enabled) {
      this.root.render(
        <React.StrictMode>
          <React.Suspense>
            <OpenK9ClientContext.Provider value={this.client}>
              <QueryClientProvider client={this.queryClient}>
                <RangeProvider>
                  <IncludeObscuredContext.Provider
                    value={this.configuration.includeObscured}
                  >
                    <Main
                      configuration={this.configuration}
                      onConfigurationChange={this.applyConfiguration}
                      onQueryStateChange={this.onQueryStateChange}
                    />
                  </IncludeObscuredContext.Provider>
                </RangeProvider>
              </QueryClientProvider>
            </OpenK9ClientContext.Provider>
          </React.Suspense>
        </React.StrictMode>,
      );
    } else {
      this.root.unmount();
    }
  }

  private getRootElement() {
    const isDevelopment = process.env.NODE_ENV === "development";
    if (!isDevelopment) {
      return document.createDocumentFragment();
    } else {
      // needed for hot-reloading in development
      const win: Window & { ["openk9-react-root"]?: DocumentFragment } =
        window as any;
      if (win["openk9-react-root"]) {
        return win["openk9-react-root"];
      } else {
        win["openk9-react-root"] = document.createDocumentFragment();
        return win["openk9-react-root"];
      }
    }
  }

  /** authenticate the user with given token */
  authenticate = ({ token }: { token?: string }) => {
    return this.client.authenticate({ token: token || "" });
  };

  /** logs out the user, all subsequent queries will be anonymous */
  deauthenticate = () => {
    return this.client.deauthenticate();
  };

  private listeners: {
    [K in keyof Events]: Set<(payload: Events[K]) => void>;
  } = {
    configurationChange: new Set(),
    queryStateChange: new Set(),
  };
  private notify<E extends keyof Events>(event: E, payload: Events[E]) {
    this.listeners[event].forEach((listener) => listener(payload as any));
  }
  addEventListener<E extends keyof Events>(
    event: E,
    listener: (payload: Events[E]) => void,
  ) {
    this.listeners[event].add(listener as any);
  }
  removeEventListener<E extends keyof Events>(
    event: E,
    listener: (payload: Events[E]) => void,
  ) {
    this.listeners[event].delete(listener as any);
  }

  private onQueryStateChange = (queryState: QueryState) => {
    this.notify("queryStateChange", queryState);
  };
}

type FiltersHorizontalConfiguration = {
  element: Element | string | null;
  callback: () => void | null;
  callbackSubmit: () => void | null;
  callbackReset: () => void | null;
  refButton?: React.RefObject<HTMLButtonElement>;
};

type FiltersHorizontalMobileConfiguration = {
  element: Element | string | null;
  isVisible: boolean;
  setIsVisible: React.Dispatch<React.SetStateAction<boolean>>;
};

type FiltersLiveMobileConfiguration = {
  element: Element | string | null;
  isVisible: boolean;
  setIsVisible: React.Dispatch<React.SetStateAction<boolean>>;
  viewTabs?: boolean | null;
  isCollapsable?: boolean | null;
  haveSearch?: boolean | null;
};

type SearchMobileConfiguration = {
  search: Element | string | null;
  isVisible: boolean;
  setIsVisible: React.Dispatch<React.SetStateAction<boolean>>;
  isShowSyntax?: boolean | undefined | null;
};

type CalendarMobileConfiguration = {
  element: Element | string | null;
  isVisible: boolean;
  setIsVisible: React.Dispatch<React.SetStateAction<boolean>>;
  startDate: any;
  setStartDate: any;
  endDate: any;
  setEndDate: any;
  focusedInput: any;
  setFocusedInput: any;
  isCLickReset: boolean;
  setIsCLickReset: React.Dispatch<React.SetStateAction<boolean>>;
};

type DataRangePickerProps = {
  element: Element | string | null;
  start?: any;
  end?: any;
};

type DataRangePickerVerticalProps = {
  element: Element | string | null;
  start?: any;
  end?: any;
  readOnly?: boolean;
  internationalLabel?: {
    labelStart?: string;
    labelEnd?: string;
    placeholderStart?: string;
    placeholderEnd?: string;
    errorFormatData?: string;
    errorSelectData?: string;
  };
};

type ResultListProps = {
  element: Element | string | null;
  changeOnOver: boolean;
  counterIsVisible?: boolean;
  label?: string;
  noResultsCustom?: React.ReactNode;
};

type SortResultConfigurableProps = {
  sort: Element | string | null;
  relevance: string;
  htmlKey?: string | null | undefined;
};

type SortResultListCustomProps = {
  selectOptions: Array<{
    value: { value: string; sort: string };
    label: string;
    sort: string;
    isDefault: boolean;
    hasAscDesc: boolean;
  }>;
  labelSort?: string | null | undefined;
  element: Element | string | null;
};

type SortableProps = {
  element: Element | string | null;
  relevance: string;
};

export type characterControlType = {
  actionCharacter(): void;
  numberOfCharacters: number;
};

type SearchProps = {
  element: Element | string | null;
  btnSearch: boolean;
  defaultValue?: string | undefined | null;
  htmlKey?: string | undefined | null;
  messageSearchIsVisible?: boolean;
  customMessageSearch?: string;
  characterControl?: characterControlType;
  actionOnClick?(): void;
  callbackClickSearch?(): void;
  callbackChangeSearch?(text: string): void;
};

type FilterProps = {
  element: Element | string | null;
  numberItems?: number | null | undefined;
  noResultMessage?: string | null | undefined;
  placeholder?: string | null | undefined;
  haveSearch?: boolean | null | undefined;
};

type ResulListPaginationProps = {
  element: Element | string | null;
  callback?: () => void | null | undefined;
  noResultsCustom?: React.ReactNode | null | undefined;
};

export type ExternalSearchTokenKind = "tabs" | "search" | "filters";

export type ExternalSearchTokenEntry = {
  kind: ExternalSearchTokenKind;
  tokens: Array<SearchToken>;
};

export type ExternalSearchTokens =
  | Array<ExternalSearchTokenEntry>
  | null
  | undefined;

export type TabsCallbackProps = ({
  callbackSelectTab,
  callbackUnselectTab,
  tabs,
  selectedTabIndex,
}: {
  callbackSelectTab: (tabSelect: { index: number }) => void;
  callbackUnselectTab: (index: number) => void;
  tabs: Tab[];
  selectedTabIndex: number;
}) => React.ReactNode;

type TabsProps = {
  element: Element | string | null;
  onAction?(): void;
  scrollMode?: boolean;
  speed?: number;
  distance?: number;
  step?: number;
  pxHiddenRightArrow?: number;
  reset?: {
    filters: boolean;
    calendar: boolean;
    sort: boolean;
    search: boolean;
  };
  readMessageScreenReader?: boolean;
  textLabelScreenReader?: string;
  tabs?: TabsCallbackProps;
  isUnselectTab: boolean;
};

type SelectProps = {
  element: Element | string | null;
  options: Options;
  extraClass?: string;
  handleChange: (event: React.ChangeEvent<HTMLSelectElement>) => void;
};

type SortResultsProps = {
  element: Element | string | null;
  extraClass?: string;
  classNameLabel?: string | undefined;
  labelText?: string | undefined;
  defaultLabelName?: string | undefined;
};

type totalResultProps = {
  element: Element | string | null;
  saveTotalResultState?: React.Dispatch<React.SetStateAction<number | null>>;
};

type activeFiltersConfigurableProps = {
  element: Element | string | null;
  actioneRemoveFilters?(): void;
  callbackRemoveFilter?(): void;
};

type SkeletonProps = {
  skeleton: Element | string | null;
  width?: string | null | undefined;
  height?: string | null | undefined;
  counter?: number | null | undefined;
  circle?: boolean | null | undefined;
  backgroundColor?: string | null | undefined;
  itereitorKey?: string | null | undefined;
  containerMax?: boolean | null | undefined;
  position?: "column" | "row";
  gap?: string | null | undefined;
};

type searchWithSuggestionsProps =
  | {
      element: Element | string | null;
      callbackSearchButton?(): void;
      ariaLabelIcon?: string;
      placeholder?: string;
    }
  | null
  | undefined;

type RemoveFiltersProps = {
  element: Element | string | null;
  itemsRemove?: resetFiltersType;
  label?: string | null | undefined;
  ariaLabel?: string | null | undefined;
  callback?: () => void;
};

export type resetFiltersType = Array<
  "filters" | "calendar" | "sort" | "search" | "language"
>;

export type TemplatesProps = Array<{
  source: string;
  Template: React.FC<any>;
  TemplateDetail: React.FC<any>;
}>;

export type ExtraClassProps = {
  classSearch?: { input?: string; button?: string } | null | undefined;
  classResultsListPagination?:
    | { buttonPagination?: string; activeButtonPagination?: string }
    | null
    | undefined;
};

export type IconsCustom =
  | {
      Search?: React.ReactNode;
    }
  | null
  | undefined;

export type queryStringMapType =
  | ({
      keyObj?: string | null | undefined;
    } & Partial<{
      text: string;
      textOnChange: string;
      filters: string;
      selection: string;
    }>)
  | null
  | undefined;

type correctionType = {
  element: Element | string | null;
  information: (
    correctedQuery: string,
    errorQuery: string,
    confirm: () => void,
    hasAutocorretion?: boolean,
    confirmedErrorQuery?: () => void,
  ) => React.ReactNode;
};

export type translationGlobalType = {
  labelStart?: string;
  labelEnd?: string;
  placeholderStart?: string;
  placeholderEnd?: string;
  errorFormatData?: string;
  errorSelectData?: string;
  filtersLabel?: string;
  calendarLabel?: string;
  buttonResetFilters?: string;
  buttonSaveFilters?: string;
  ariaLabelSave?: string;
  ariaLabelReset?: string;
  labelContainerDateTitleStart?: string;
  labelContainerDateTitleEnd?: string;
};

type allFiltersConfigurableProps = {
  element: Element | string | null;
  typeFilters: TypeAllFilters;
  translationLabel?: translationGlobalType;
  callbackSave?(): void | null | undefined;
  callbackReset?(): void | null | undefined;
};

export type Configuration = {
  // simple types
  autocompleteEnabled: boolean;
  autoselectTab?: boolean | null | undefined;
  debounceTimeSearch: number | null | undefined;
  defaultTokens: Array<SearchToken>;
  externalSearchTokens?: ExternalSearchTokens;
  defaultString: string | null | undefined;
  extraClass?: ExtraClassProps | null | undefined;
  /**
   * Ask also for the results the user cannot read, which arrive obscured (#2489).
   * Turn it on only after adapting the custom templates: they receive them too.
   */
  includeObscured: boolean;
  languageSelect: string | null | undefined;
  enabled: boolean;
  callbackClient(): void | null | undefined;
  filterTokens: Array<SearchToken>;
  icons: IconsCustom;
  /**
   * @deprecated Not read by the ui: it does not turn the Query Analysis on or
   * off. Use `useQueryAnalysis` until the Query Analysis is removed.
   */
  isQueryAnalysis: boolean | null;
  isActiveSkeleton: {
    results?: boolean | null;
    filters?: boolean | null;
    tabs?: boolean | null;
  } | null;
  filtersMobileBasicCallback: () => void | null | undefined;
  mobileFiltersBasicLiveChange:
    | {
        closeFiltersMobileLiveChangeCallback?: () => void | null | undefined;
        applyfiltersMobileLiveChangeCallback?: () => void | null | undefined;
        viewTabs?: boolean | null | undefined;
        addExtraClass?: string | null | undefined;
      }
    | null
    | undefined;
  numberResult: number | null | undefined;
  numberResultOfFilters: number | null | undefined;
  memoryResults: boolean | null | undefined;
  /**
   * @deprecated It selects the Query Analysis tokens, which will be removed:
   * use `autocompleteEnabled` with an Autocomplete associated to the bucket.
   */
  searchAutoselect: boolean;
  /**
   * @deprecated It writes the chosen Query Analysis token into the search
   * text, and the Query Analysis will be removed: use `autocompleteEnabled`
   * with an Autocomplete associated to the bucket.
   */
  searchReplaceText: boolean;
  skeletonTabsCustom: React.ReactNode | null;
  skeletonResultsCustom: React.ReactNode | null;
  skeletonFiltersCustom: React.ReactNode | null;
  skeletonSuggestionCustom: React.ReactNode | null;
  sort: Array<RestApi.SortField>;
  /**
   * @deprecated It colours the Query Analysis tokens, which will be removed:
   * use `autocompleteEnabled` with an Autocomplete associated to the bucket.
   */
  showSyntax: boolean;
  styledSkeletonResults:
    | { background?: string | undefined | null }
    | null
    | undefined;
  tenant: string | null;
  token: string | null;
  /**
   * @deprecated The Query Analysis will be removed: use `autocompleteEnabled`
   * with an Autocomplete associated to the bucket.
   */
  useQueryAnalysis: boolean;
  useOAuth2: boolean;
  /** start the OIDC login on load instead of waiting for the Login button */
  requireLogin: boolean;
  useGenerativeApi: boolean | null | undefined;
  useQueryString: boolean;
  useQueryStringFilters: boolean;
  useFilterConfiguration: boolean;
  viewButton: boolean;
  waitForToken: boolean;
  // element types
  activeFilters: Element | string | null;
  calendar: Element | string | null;
  calendarVertical: Element | string | null;
  changeLanguage: Element | string | null;
  detailMobile: Element | string | null;
  details: Element | string | null;
  filters: Element | string | null;
  filtersMobileBasic: Element | string | null;
  generateResponse: Element | string | null;
  login: Element | string | null;
  queryStringValues: queryStringValues;
  queryStringMap: queryStringMapType;
  results: Element | string | null;
  search: Element | string | null;
  searchWithButton: Element | string | null;
  sortable: Element | string | null;
  tabs: Element | string | null;
  totalResult: Element | string | null;
  totalResultMobile: Element | string | null;
  removeFilters: Element | string | null;
  // configurable types
  activeFiltersConfigurable: activeFiltersConfigurableProps | null | undefined;
  allFilters: allFiltersConfigurableProps | undefined | null;
  calendarMobile: CalendarMobileConfiguration | null;
  correction: correctionType | undefined | null;
  dataRangePicker: DataRangePickerProps | null;
  dataRangePickerVertical: DataRangePickerVerticalProps | null;
  filtersConfigurable: FilterProps | null;
  filtersHorizontal: FiltersHorizontalConfiguration | null;
  filtersMobile: FiltersHorizontalMobileConfiguration | null;
  filtersMobileLiveChange: FiltersLiveMobileConfiguration | null;
  filtersMobileLiveChangeBasic: Element | string | null;
  removeFiltersConfigurable: RemoveFiltersProps | null;
  resultList: ResultListProps | null;
  resultListPagination: ResulListPaginationProps | null;
  resultsDisplayMode: ResultsDisplayMode;
  searchConfigurable: SearchProps | null;
  searchWithSuggestions: searchWithSuggestionsProps;
  searchMobile: SearchMobileConfiguration | null;
  select: SelectProps | null;
  skeleton: SkeletonProps | null;
  sortableConfigurable: SortableProps | null;
  sortResults: SortResultsProps | null;
  sortResultConfigurable: SortResultConfigurableProps | null;
  sortResultListCustom: SortResultListCustomProps | null;
  tabsConfigurable: TabsProps | null;
  template: TemplatesProps | null;
  totalResultConfigurable: totalResultProps | null;
  // functions
  changeSortResult: (
    sort: Array<RestApi.SortField>,
  ) => Array<RestApi.SortField>;
  overrideTabs: (tabs: Array<Tab>) => Array<Tab>;
};

const defaultConfiguration: Configuration = {
  autocompleteEnabled: false,
  activeFilters: null,
  activeFiltersConfigurable: null,
  allFilters: null,
  callbackClient: () => null,
  calendar: null,
  calendarMobile: null,
  calendarVertical: null,
  changeLanguage: null,
  correction: null,
  dataRangePicker: null,
  dataRangePickerVertical: null,
  defaultString: null,
  extraClass: null,
  languageSelect: null,
  debounceTimeSearch: null,
  defaultTokens: [],
  externalSearchTokens: null,
  detailMobile: null,
  details: null,
  enabled: false,
  filters: null,
  filtersConfigurable: null,
  filtersHorizontal: null,
  filtersMobile: null,
  filtersMobileLiveChange: null,
  filtersMobileLiveChangeBasic: null,
  mobileFiltersBasicLiveChange: null,
  filtersMobileBasic: null,
  filtersMobileBasicCallback: () => null,
  filterTokens: [],
  generateResponse: null,
  icons: null,
  isActiveSkeleton: { results: null, filters: null, tabs: null },
  isQueryAnalysis: true,
  login: null,
  memoryResults: null,
  numberResult: null,
  numberResultOfFilters: null,
  queryStringValues: null,
  queryStringMap: null,
  removeFilters: null,
  removeFiltersConfigurable: null,
  resultList: null,
  resultListPagination: null,
  results: null,
  resultsDisplayMode: { type: "infinite" },
  search: null,
  searchWithButton: null,
  select: null,
  searchAutoselect: true,
  searchConfigurable: null,
  searchMobile: null,
  searchReplaceText: true,
  searchWithSuggestions: null,
  showSyntax: true,
  skeleton: null,
  sort: [],
  sortResults: null,
  sortable: null,
  sortableConfigurable: null,
  sortResultConfigurable: null,
  sortResultListCustom: null,
  skeletonFiltersCustom: null,
  skeletonResultsCustom: null,
  skeletonSuggestionCustom: null,
  skeletonTabsCustom: null,
  styledSkeletonResults: null,
  tabs: null,
  tabsConfigurable: null,
  template: null,
  tenant: null,
  token: null,
  totalResult: null,
  totalResultConfigurable: null,
  totalResultMobile: null,
  useGenerativeApi: null,
  useQueryAnalysis: true,
  useOAuth2: true,
  requireLogin: false,
  useQueryString: true,
  useQueryStringFilters: true,
  useFilterConfiguration: true,
  viewButton: false,
  waitForToken: false,
  includeObscured: false,
  changeSortResult: (sort) => sort,
  overrideTabs: (tabs) => tabs,
};

export type ConfigurationUpdateFunction = (
  configuration:
    | Partial<Configuration>
    | ((configuration: Configuration) => Partial<Configuration>),
) => void;

type Events = {
  configurationChange: Configuration;
  queryStateChange: QueryState;
};

window.OpenK9 = OpenK9;
declare global {
  interface Window {
    OpenK9: typeof OpenK9;
  }
}

export type queryStringValues =
  | ("text" | "selection" | "textOnChange" | "filters")[]
  | null
  | undefined;
