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

package io.openk9.datasource.config;

import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.stream.Collectors;

import jakarta.inject.Inject;

import io.openk9.datasource.EntitiesUtils;
import io.openk9.datasource.Initializer;
import io.openk9.datasource.config.model.ConfigEntity;
import io.openk9.datasource.config.model.ConfigEntityType;
import io.openk9.datasource.config.model.ConfigMetadata;
import io.openk9.datasource.config.model.ConfigPackage;
import io.openk9.datasource.config.model.ImportMode;
import io.openk9.datasource.config.model.ImportReport;
import io.openk9.datasource.config.model.PlannedAction;
import io.openk9.datasource.config.model.representation.AclMappingRepresentation;
import io.openk9.datasource.config.model.representation.EnrichPipelineItemRepresentation;
import io.openk9.datasource.model.AclMapping;
import io.openk9.datasource.model.Analyzer;
import io.openk9.datasource.model.Autocomplete;
import io.openk9.datasource.model.Bucket;
import io.openk9.datasource.model.CharFilter;
import io.openk9.datasource.model.Datasource;
import io.openk9.datasource.model.DocType;
import io.openk9.datasource.model.DocTypeField;
import io.openk9.datasource.model.EmbeddingModel;
import io.openk9.datasource.model.EnrichItem;
import io.openk9.datasource.model.EnrichPipeline;
import io.openk9.datasource.model.EnrichPipelineItem;
import io.openk9.datasource.model.EnrichPipelineItemKey;
import io.openk9.datasource.model.FieldType;
import io.openk9.datasource.model.PluginDriver;
import io.openk9.datasource.model.PluginDriverDocTypeFieldKey;
import io.openk9.datasource.model.QueryParserType;
import io.openk9.datasource.model.RAGConfiguration;
import io.openk9.datasource.model.RAGType;
import io.openk9.datasource.model.ResultAclConfig;
import io.openk9.datasource.model.Sorting;
import io.openk9.datasource.model.TenantBinding;
import io.openk9.datasource.model.UserField;
import io.openk9.datasource.model.dto.base.AnalyzerDTO;
import io.openk9.datasource.model.dto.base.AutocompleteDTO;
import io.openk9.datasource.model.dto.base.BucketDTO;
import io.openk9.datasource.model.dto.base.CharFilterDTO;
import io.openk9.datasource.model.dto.base.DataIndexDTO;
import io.openk9.datasource.model.dto.base.DatasourceDTO;
import io.openk9.datasource.model.dto.base.DocTypeDTO;
import io.openk9.datasource.model.dto.base.DocTypeFieldDTO;
import io.openk9.datasource.model.dto.base.EmbeddingModelDTO;
import io.openk9.datasource.model.dto.base.EnrichPipelineDTO;
import io.openk9.datasource.model.dto.base.QueryParserConfigDTO;
import io.openk9.datasource.model.dto.base.ResultAclConfigDTO;
import io.openk9.datasource.model.dto.base.SearchConfigDTO;
import io.openk9.datasource.model.dto.base.SortingDTO;
import io.openk9.datasource.model.dto.base.SuggestionCategoryDTO;
import io.openk9.datasource.model.dto.base.TabDTO;
import io.openk9.datasource.model.dto.base.TokenFilterDTO;
import io.openk9.datasource.model.dto.base.TokenizerDTO;
import io.openk9.datasource.model.dto.request.AnalyzerWithListsDTO;
import io.openk9.datasource.model.dto.request.CreateRAGConfigurationDTO;
import io.openk9.datasource.service.AnalyzerService;
import io.openk9.datasource.service.AutocompleteService;
import io.openk9.datasource.service.BucketService;
import io.openk9.datasource.service.CharFilterService;
import io.openk9.datasource.service.DatasourceConnectionObjects;
import io.openk9.datasource.service.DatasourceService;
import io.openk9.datasource.service.DocTypeFieldService;
import io.openk9.datasource.service.DocTypeService;
import io.openk9.datasource.service.EmbeddingModelService;
import io.openk9.datasource.service.EnrichPipelineService;
import io.openk9.datasource.service.PluginDriverService;
import io.openk9.datasource.service.RAGConfigurationService;
import io.openk9.datasource.service.ResultAclConfigService;
import io.openk9.datasource.service.SortingService;
import io.openk9.datasource.service.SuggestionCategoryService;
import io.openk9.datasource.service.TabService;
import io.openk9.datasource.service.TokenFilterService;
import io.openk9.datasource.service.TokenizerService;

import com.fasterxml.jackson.core.JsonProcessingException;
import com.fasterxml.jackson.databind.ObjectMapper;
import io.quarkus.test.junit.QuarkusTest;
import org.hibernate.reactive.mutiny.Mutiny;
import org.junit.jupiter.api.Test;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertInstanceOf;
import static org.junit.jupiter.api.Assertions.assertNotNull;
import static org.junit.jupiter.api.Assertions.assertNull;
import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.junit.jupiter.api.Assertions.assertTrue;

/**
 * Integration test for the transactional importer. The boot runs
 * {@code createDefault("public")}, so the tenant is populated; we export it with
 * the (green) exporter to obtain a realistic package and apply it back against the
 * same tenant, then extend the package with a new subgraph to exercise creation
 * and association rewiring.
 */
@QuarkusTest
public class ConfigImporterTest {

	private static final String TENANT_ID = "public";

	private static final String ENTITY_NAME_PREFIX = "ConfigImporterTest - ";
	private static final String DOC_TYPE_NAME = ENTITY_NAME_PREFIX + "doc-type";
	private static final String DOC_TYPE_FIELD_NAME = ENTITY_NAME_PREFIX + "field";
	private static final String SECRET_CHAR_FILTER_NAME =
		ENTITY_NAME_PREFIX + "secret-char-filter";
	private static final String CREATED_CHAR_FILTER_NAME =
		ENTITY_NAME_PREFIX + "created-char-filter";
	private static final String EMPTIED_CHAR_FILTER_NAME =
		ENTITY_NAME_PREFIX + "emptied-char-filter";
	private static final String NESTED_CHAR_FILTER_NAME =
		ENTITY_NAME_PREFIX + "nested-char-filter";
	private static final String EXISTING_REF_FIELD_NAME =
		ENTITY_NAME_PREFIX + "existing-ref-field";
	private static final String RAG_CONFIGURATION_NAME =
		ENTITY_NAME_PREFIX + "rag-config";
	private static final String ROLLBACK_CHAR_FILTER_NAME =
		ENTITY_NAME_PREFIX + "rollback-char-filter";
	private static final String CONFLICT_CHAR_FILTER_NAME =
		ENTITY_NAME_PREFIX + "conflict-char-filter";
	private static final String DRYRUN_CHAR_FILTER_NAME =
		ENTITY_NAME_PREFIX + "dryrun-char-filter";
	private static final String DANGLING_FIELD_NAME =
		ENTITY_NAME_PREFIX + "dangling-field";
	private static final String ACL_DOC_TYPE_NAME =
		ENTITY_NAME_PREFIX + "result-acl-doc-type";
	private static final String ACL_TITLE_NAME =
		ENTITY_NAME_PREFIX + "result-acl-title";
	private static final String INDEX_DATASOURCE_NAME =
		ENTITY_NAME_PREFIX + "index-datasource";
	private static final String NEW_DATASOURCE_NAME =
		ENTITY_NAME_PREFIX + "new-datasource";
	private static final String ACL_DATE_NAME =
		ENTITY_NAME_PREFIX + "result-acl-date";
	private static final String SKIP_JOINS_PIPELINE_NAME =
		ENTITY_NAME_PREFIX + "skip-joins-pipeline";
	private static final String OVERWRITE_JOINS_PIPELINE_NAME =
		ENTITY_NAME_PREFIX + "overwrite-joins-pipeline";
	private static final String CREATED_PIPELINE_NAME =
		ENTITY_NAME_PREFIX + "created-pipeline";
	private static final String OLD_EMBEDDING_MODEL_NAME =
		ENTITY_NAME_PREFIX + "old-embedding-model";
	private static final String BOUND_EMBEDDING_MODEL_NAME =
		ENTITY_NAME_PREFIX + "bound-embedding-model";
	private static final String SWITCHED_EMBEDDING_MODEL_NAME =
		ENTITY_NAME_PREFIX + "switched-embedding-model";
	private static final String SHARED_SORTING_NAME =
		ENTITY_NAME_PREFIX + "Shared-Sorting";
	private static final String CASE_SORTING_NAME =
		ENTITY_NAME_PREFIX + "Case-Sorting";
	private static final String SKIP_SORTING_NAME =
		ENTITY_NAME_PREFIX + "Skip-Sorting";

	private static final String SHARED_FIELD_NAME =
		ENTITY_NAME_PREFIX + "shared-field";
	private static final String SHARED_SEARCH_CONFIG_NAME =
		ENTITY_NAME_PREFIX + "shared-search-config";

	private static final Float SEEDED_SORTING_PRIORITY = 1f;
	private static final Float IMPORTED_SORTING_PRIORITY = 9f;
	private static final String UNRESOLVED_AUTOCOMPLETE_NAME =
		ENTITY_NAME_PREFIX + "unresolved-autocomplete";
	private static final String UNRESOLVED_FIELD_ONE_NAME =
		ENTITY_NAME_PREFIX + "unresolved-field-one";
	private static final String UNRESOLVED_FIELD_TWO_NAME =
		ENTITY_NAME_PREFIX + "unresolved-field-two";
	private static final String SHALLOW_LANGUAGES_BUCKET_NAME =
		ENTITY_NAME_PREFIX + "shallow-languages";
	private static final String REPLACED_TABS_BUCKET_NAME =
		ENTITY_NAME_PREFIX + "replaced-tabs";
	private static final String PARTIAL_TABS_BUCKET_NAME =
		ENTITY_NAME_PREFIX + "partial-tabs";
	private static final String BLOCKED_AUTOCOMPLETE_NAME =
		ENTITY_NAME_PREFIX + "blocked-autocomplete";
	private static final String OPTIONAL_REFERENCE_CATEGORY_NAME =
		ENTITY_NAME_PREFIX + "optional-reference-category";
	private static final String INVALID_AUTOCOMPLETE_NAME =
		ENTITY_NAME_PREFIX + "invalid-autocomplete";
	private static final String INVALID_AUTOCOMPLETE_FIELD_NAME =
		ENTITY_NAME_PREFIX + "invalid-autocomplete-field";
	private static final String VALID_CATEGORY_NAME =
		ENTITY_NAME_PREFIX + "valid-category-after-invalid-autocomplete";
	private static final String COPIED_AUTOCOMPLETE_NAME =
		ENTITY_NAME_PREFIX + "copied-autocomplete";
	private static final String AUTOCOMPLETE_COPY_NAME =
		ENTITY_NAME_PREFIX + "autocomplete-copy";
	private static final String COPIED_FIELD_ONE_NAME =
		ENTITY_NAME_PREFIX + "copied-field-one";
	private static final String COPIED_FIELD_TWO_NAME =
		ENTITY_NAME_PREFIX + "copied-field-two";
	private static final String TO_STANDARD_ANALYZER_NAME =
		ENTITY_NAME_PREFIX + "to-standard-analyzer";
	private static final String STANDARD_ANALYZER_NAME =
		ENTITY_NAME_PREFIX + "standard-analyzer";
	private static final String STANDARD_ANALYZER_CHAR_FILTER_NAME =
		ENTITY_NAME_PREFIX + "standard-analyzer-char-filter";
	private static final String OTHER_TYPE_ANALYZER_NAME =
		ENTITY_NAME_PREFIX + "other-type-analyzer";
	private static final String UNTYPED_CONFIG_ANALYZER_NAME =
		ENTITY_NAME_PREFIX + "untyped-config-analyzer";
	private static final String UNTYPED_ANALYZER_NAME =
		ENTITY_NAME_PREFIX + "untyped-analyzer";

	@Inject
	ConfigExporter configExporter;

	@Inject
	ConfigImporter configImporter;

	@Inject
	Mutiny.SessionFactory sessionFactory;

	@Inject
	DocTypeService docTypeService;

	@Inject
	DocTypeFieldService docTypeFieldService;

	@Inject
	CharFilterService charFilterService;

	@Inject
	RAGConfigurationService ragConfigurationService;

	@Inject
	ResultAclConfigService resultAclConfigService;

	@Inject
	EnrichPipelineService enrichPipelineService;

	@Inject
	EmbeddingModelService embeddingModelService;

	@Inject
	ObjectMapper objectMapper;

	@Inject
	SortingService sortingService;

	@Inject
	AutocompleteService autocompleteService;

	@Inject
	BucketService bucketService;

	@Inject
	TabService tabService;

	@Inject
	SuggestionCategoryService suggestionCategoryService;

	@Inject
	DatasourceService datasourceService;

	@Inject
	PluginDriverService pluginDriverService;

	@Inject
	AnalyzerService analyzerService;

	@Inject
	TokenFilterService tokenFilterService;

	@Inject
	TokenizerService tokenizerService;

	private static final String COUNT_JOIN_ROWS =
		"select count(i) from EnrichPipelineItem i";
	private static final String COUNT_ACL_MAPPING_ROWS =
		"select count(a) from AclMapping a";

	@Test
	void round_trip_in_skip_mode_creates_nothing() {
		ConfigPackage pkg = configExporter.export(TENANT_ID).await().indefinitely();
		long itemsBefore = count(COUNT_JOIN_ROWS);

		ImportReport result =
			configImporter.importConfig(TENANT_ID, pkg, ImportMode.SKIP, false)
				.await().indefinitely();

		assertEquals(0, result.created(),
			"round-trip against the same tenant must create nothing");
		assertEquals(0, result.overwritten(),
			"SKIP must overwrite nothing, join entities included");
		assertTrue(result.skipped() > 0, "every existing entity must be skipped");
		assertEquals(
			pkg.getEntities().size(),
			result.created() + result.overwritten() + result.skipped(),
			"every package entity, join entities included, must be counted");
		assertEquals(itemsBefore, count(COUNT_JOIN_ROWS),
			"join rows must not be duplicated");
	}

	@Test
	void round_trip_in_overwrite_mode_is_idempotent() {
		ConfigPackage pkg = configExporter.export(TENANT_ID).await().indefinitely();
		long itemsBefore = count(COUNT_JOIN_ROWS);

		ImportReport result =
			configImporter.importConfig(TENANT_ID, pkg, ImportMode.OVERWRITE, false)
				.await().indefinitely();

		assertEquals(0, result.created());
		assertTrue(result.overwritten() > 0);
		assertEquals(itemsBefore, count(COUNT_JOIN_ROWS),
			"overwriting must not duplicate join rows");
	}

	@Test
	void a_new_subgraph_is_created_and_its_association_is_wired() {
		ConfigPackage pkg = configExporter.export(TENANT_ID).await().indefinitely();

		ConfigEntity newDocType = new ConfigEntity(
			"DOC_TYPE-NEW",
			ConfigEntityType.DOC_TYPE,
			DOC_TYPE_NAME,
			DocTypeDTO.builder().name(DOC_TYPE_NAME).build(),
			new LinkedHashMap<>(),
			null);

		Map<String, List<String>> fieldRefs = new LinkedHashMap<>();
		fieldRefs.put("docType", List.of("DOC_TYPE-NEW"));

		ConfigEntity newField = new ConfigEntity(
			"DOC_TYPE_FIELD-NEW",
			ConfigEntityType.DOC_TYPE_FIELD,
			DOC_TYPE_FIELD_NAME,
			DocTypeFieldDTO.builder()
				.name(DOC_TYPE_FIELD_NAME)
				.fieldName("zz-field-name")
				.fieldType(FieldType.TEXT)
				.build(),
			fieldRefs,
			null);

		List<ConfigEntity> entities = new ArrayList<>(pkg.getEntities());
		entities.add(newDocType);
		entities.add(newField);
		ConfigPackage augmented = new ConfigPackage(
			pkg.getSchemaVersion(), pkg.getMetadata(), entities);

		ImportReport result =
			configImporter.importConfig(TENANT_ID, augmented, ImportMode.SKIP, false)
				.await().indefinitely();

		Long docTypeId = result.resolvedIds().get("DOC_TYPE-NEW");
		Long fieldId = result.resolvedIds().get("DOC_TYPE_FIELD-NEW");
		assertNotNull(docTypeId, "the new doc type must have been created");
		assertNotNull(fieldId, "the new doc type field must have been created");

		// Reload the field and assert its docType FK points at the new doc type:
		// this proves create + to-one association rewiring + topological order.
		Long wiredDocTypeId = sessionFactory.withTransaction(TENANT_ID, (s, t) ->
			s.find(DocTypeField.class, fieldId)
				.chain(field -> s.fetch(field.getDocType()))
				.map(DocType::getId)
		).await().indefinitely();

		assertEquals(docTypeId, wiredDocTypeId,
			"the created field must be wired to the created doc type");

		// Created in this method (not in setup): remove it here, the field
		// first so the doc-type FK is released before the doc-type is deleted.
		EntitiesUtils.removeEntity(fieldId, docTypeFieldService, sessionFactory);
		EntitiesUtils.removeEntity(docTypeId, docTypeService, sessionFactory);
	}

	@Test
	void a_new_field_referencing_an_unloaded_doc_type_is_wired() {
		// A new field pointing at an existing (SKIP, hence not loaded) doc type:
		// its docType is only known by id, so the importer must load it rather
		// than set a bare proxy - a reactive session cannot lazily fetch one,
		// and DocTypeField.getPath reads docType.getName() at the first read.
		// Asserts the wiring; it does not itself read the path. Exercises the
		// partial / cross-tenant case the full-package round-trips do not,
		// because there every referenced entity is itself processed and thus
		// already loaded.

		ConfigPackage pkg = configExporter.export(TENANT_ID).await().indefinitely();

		String existingDocTypeRef = pkg.getEntities().stream()
			.filter(entity -> entity.getType() == ConfigEntityType.DOC_TYPE)
			.map(ConfigEntity::getRef)
			.findFirst()
			.orElseThrow(() ->
				new IllegalStateException("the default tenant must have doc types"));

		Map<String, List<String>> fieldRefs = new LinkedHashMap<>();
		fieldRefs.put("docType", List.of(existingDocTypeRef));

		ConfigEntity newField = new ConfigEntity(
			"DOC_TYPE_FIELD-EXISTING-REF",
			ConfigEntityType.DOC_TYPE_FIELD,
			EXISTING_REF_FIELD_NAME,
			DocTypeFieldDTO.builder()
				.name(EXISTING_REF_FIELD_NAME)
				.fieldName(EXISTING_REF_FIELD_NAME + "-fn")
				.fieldType(FieldType.TEXT)
				.build(),
			fieldRefs,
			null);

		List<ConfigEntity> entities = new ArrayList<>(pkg.getEntities());
		entities.add(newField);
		ConfigPackage augmented = new ConfigPackage(
			pkg.getSchemaVersion(), pkg.getMetadata(), entities);

		ImportReport result =
			configImporter.importConfig(TENANT_ID, augmented, ImportMode.SKIP, false)
				.await().indefinitely();

		Long existingDocTypeId = result.resolvedIds().get(existingDocTypeRef);
		Long fieldId = result.resolvedIds().get("DOC_TYPE_FIELD-EXISTING-REF");
		assertNotNull(fieldId, "the new field must have been created");

		Long wiredDocTypeId = sessionFactory.withTransaction(TENANT_ID, (s, t) ->
			s.find(DocTypeField.class, fieldId)
				.chain(field -> s.fetch(field.getDocType()))
				.map(DocType::getId)
		).await().indefinitely();

		assertEquals(existingDocTypeId, wiredDocTypeId,
			"the created field must be wired to the existing doc type");

		// Created in this method: remove only the field; the doc type pre-existed.
		EntitiesUtils.removeEntity(fieldId, docTypeFieldService, sessionFactory);
	}

	@Test
	void a_new_rag_configuration_is_created_with_its_type() {
		// RAGConfiguration declares CreateRAGConfigurationDTO as its attributes, a
		// subtype carrying the mandatory type. Creating one on import must persist
		// that type: mapping through the entity's base K9EntityMapper (typed on the
		// base DTO) would drop it and fail the whole import on the NOT NULL column.
		// The round-trips above never hit this: an existing RAGConfiguration is
		// SKIP'd (no create) and overwrite leaves the immutable type untouched.
		ConfigPackage pkg = configExporter.export(TENANT_ID).await().indefinitely();

		ConfigEntity newRag = new ConfigEntity(
			"RAG_CONFIGURATION-NEW",
			ConfigEntityType.RAG_CONFIGURATION,
			RAG_CONFIGURATION_NAME,
			CreateRAGConfigurationDTO.builder()
				.name(RAG_CONFIGURATION_NAME)
				.type(RAGType.CHAT_RAG)
				.build(),
			new LinkedHashMap<>(),
			null);

		List<ConfigEntity> entities = new ArrayList<>(pkg.getEntities());
		entities.add(newRag);
		ConfigPackage augmented = new ConfigPackage(
			pkg.getSchemaVersion(), pkg.getMetadata(), entities);

		ImportReport result =
			configImporter.importConfig(TENANT_ID, augmented, ImportMode.SKIP, false)
				.await().indefinitely();

		Long ragId = result.resolvedIds().get("RAG_CONFIGURATION-NEW");
		assertNotNull(ragId, "the new RAG configuration must have been created");

		RAGType storedType = sessionFactory.withTransaction(TENANT_ID, (s, t) ->
			s.find(RAGConfiguration.class, ragId).map(RAGConfiguration::getType)
		).await().indefinitely();

		assertEquals(RAGType.CHAT_RAG, storedType,
			"the mandatory type from the declared DTO must be persisted on create");

		// Delete the RAG configuration created by this method.
		EntitiesUtils.removeEntity(ragId, ragConfigurationService, sessionFactory);
	}

	@Test
	void overwrite_restores_a_redacted_secret_from_the_target() {
		// Seed an entity carrying a secret inside its jsonConfig. The exporter
		// redacts it to the placeholder, so re-importing in overwrite mode must
		// restore the stored value rather than persist the placeholder (the case
		// a plain strip-and-patch would get wrong, since jsonConfig is one column).
		String secret = "s3cr3t-value";
		Long id = seedCharFilter(
			SECRET_CHAR_FILTER_NAME,
			"{\"password\":\"" + secret + "\",\"mapping\":\"a=>b\"}");

		ConfigPackage pkg = configExporter.export(TENANT_ID).await().indefinitely();
		configImporter.importConfig(TENANT_ID, pkg, ImportMode.OVERWRITE, false)
			.await().indefinitely();

		String stored = loadCharFilterJsonConfig(id);
		assertTrue(stored.contains(secret),
			"the real secret must survive the overwrite");
		assertFalse(stored.contains(ConfigRedactor.PLACEHOLDER),
			"the redaction placeholder must never be persisted");

		// Delete the char filter created by this method.
		EntitiesUtils.removeEntity(id, charFilterService, sessionFactory);
	}

	@Test
	void create_never_persists_the_redaction_placeholder() {
		ConfigPackage pkg = configExporter.export(TENANT_ID).await().indefinitely();

		// A brand new entity whose secret arrives already redacted: there is no
		// target to restore from, so the redacted key is kept with an empty value,
		// in its original position, and the placeholder is never stored.
		ConfigEntity redacted = new ConfigEntity(
			"CHAR_FILTER-NEW",
			ConfigEntityType.CHAR_FILTER,
			CREATED_CHAR_FILTER_NAME,
			CharFilterDTO.builder()
				.name(CREATED_CHAR_FILTER_NAME)
				.type("html_strip")
				.jsonConfig(
					"{\"user\":\"u\",\"password\":\""
						+ ConfigRedactor.PLACEHOLDER + "\",\"mapping\":\"a=>b\"}")
				.build(),
			new LinkedHashMap<>(),
			List.of("jsonConfig.password"));

		List<ConfigEntity> entities = new ArrayList<>(pkg.getEntities());
		entities.add(redacted);
		ConfigPackage augmented = new ConfigPackage(
			pkg.getSchemaVersion(), pkg.getMetadata(), entities);

		ImportReport result =
			configImporter.importConfig(TENANT_ID, augmented, ImportMode.SKIP, false)
				.await().indefinitely();

		Long id = result.resolvedIds().get("CHAR_FILTER-NEW");
		assertNotNull(id, "the new char filter must have been created");
		assertEquals(
			"{\"user\":\"u\",\"password\":\"\",\"mapping\":\"a=>b\"}",
			loadCharFilterJsonConfig(id),
			"create must keep the key emptied, never persisting the placeholder");
		assertTrue(
			result.secretsToReenter().stream().anyMatch(secret ->
				"CHAR_FILTER-NEW".equals(secret.ref())
					&& secret.fields().contains("jsonConfig.password")),
			"the emptied secret must still be listed to re-enter");

		// Delete the char filter created by this method.
		EntitiesUtils.removeEntity(id, charFilterService, sessionFactory);
	}

	@Test
	void overwrite_creates_an_empty_secret_when_the_target_lacks_the_key() {
		// 1. Seed a target whose jsonConfig has no value for the redacted key
		Long id = seedCharFilter(
			EMPTIED_CHAR_FILTER_NAME, "{\"mapping\":\"a=>b\"}");

		// 2. Overwrite with a package carrying the secret already redacted
		ConfigEntity redacted = new ConfigEntity(
			"CHAR_FILTER-EMPTIED",
			ConfigEntityType.CHAR_FILTER,
			EMPTIED_CHAR_FILTER_NAME,
			CharFilterDTO.builder()
				.name(EMPTIED_CHAR_FILTER_NAME)
				.type("html_strip")
				.jsonConfig(
					"{\"password\":\"" + ConfigRedactor.PLACEHOLDER
						+ "\",\"mapping\":\"a=>b\"}")
				.build(),
			new LinkedHashMap<>(),
			List.of("jsonConfig.password"));
		ConfigPackage pkg = configExporter.export(TENANT_ID).await().indefinitely();
		List<ConfigEntity> entities = new ArrayList<>(pkg.getEntities());
		// the export already carries the seeded char filter: replace it, since two
		// entities on one natural key make the package ambiguous
		entities.removeIf(entity ->
			entity.getAttributes() instanceof CharFilterDTO dto
				&& EMPTIED_CHAR_FILTER_NAME.equals(dto.getName()));
		entities.add(redacted);
		ConfigPackage augmented = new ConfigPackage(
			pkg.getSchemaVersion(), pkg.getMetadata(), entities);

		configImporter.importConfig(
			TENANT_ID, augmented, ImportMode.OVERWRITE, false
		).await().indefinitely();

		// the key is created empty instead of being omitted
		assertEquals(
			"{\"password\":\"\",\"mapping\":\"a=>b\"}",
			loadCharFilterJsonConfig(id));

		// Delete the char filter created by this method.
		EntitiesUtils.removeEntity(id, charFilterService, sessionFactory);
	}

	@Test
	void create_keeps_a_nested_secret_key_with_an_empty_value() {
		ConfigPackage pkg = configExporter.export(TENANT_ID).await().indefinitely();

		// A redacted secret nested inside an object of the jsonConfig
		ConfigEntity redacted = new ConfigEntity(
			"CHAR_FILTER-NESTED",
			ConfigEntityType.CHAR_FILTER,
			NESTED_CHAR_FILTER_NAME,
			CharFilterDTO.builder()
				.name(NESTED_CHAR_FILTER_NAME)
				.type("html_strip")
				.jsonConfig(
					"{\"auth\":{\"user\":\"u\",\"password\":\""
						+ ConfigRedactor.PLACEHOLDER + "\"}}")
				.build(),
			new LinkedHashMap<>(),
			List.of("jsonConfig.auth.password"));
		List<ConfigEntity> entities = new ArrayList<>(pkg.getEntities());
		entities.add(redacted);
		ConfigPackage augmented = new ConfigPackage(
			pkg.getSchemaVersion(), pkg.getMetadata(), entities);

		ImportReport result =
			configImporter.importConfig(TENANT_ID, augmented, ImportMode.SKIP, false)
				.await().indefinitely();

		Long id = result.resolvedIds().get("CHAR_FILTER-NESTED");
		assertNotNull(id, "the new char filter must have been created");
		assertEquals(
			"{\"auth\":{\"user\":\"u\",\"password\":\"\"}}",
			loadCharFilterJsonConfig(id));

		// Delete the char filter created by this method.
		EntitiesUtils.removeEntity(id, charFilterService, sessionFactory);
	}

	@Test
	void an_error_during_apply_rolls_back_the_whole_import() {
		// A new char filter is followed by one whose name exceeds the varchar(255)
		// column, so the second CREATE fails at flush. The whole apply runs in one
		// transaction, so the first (already flushed) insert must be rolled back:
		// afterwards no row carries its name.
		ConfigPackage pkg = configExporter.export(TENANT_ID).await().indefinitely();

		List<ConfigEntity> entities = new ArrayList<>(pkg.getEntities());
		entities.add(charFilterNode("CHAR_FILTER-ROLLBACK-A", ROLLBACK_CHAR_FILTER_NAME));
		entities.add(charFilterNode("CHAR_FILTER-ROLLBACK-B", "x".repeat(256)));
		ConfigPackage augmented = new ConfigPackage(
			pkg.getSchemaVersion(), pkg.getMetadata(), entities);

		assertThrows(Exception.class, () ->
			configImporter.importConfig(TENANT_ID, augmented, ImportMode.SKIP, false)
				.await().indefinitely());

		assertEquals(
			0L, countCharFilterByName(ROLLBACK_CHAR_FILTER_NAME),
			"a failed apply must roll back the flushed insert: no row keeps the name");
	}

	@Test
	void a_natural_key_shared_in_the_package_rejects_the_import() {
		// Three package sortings share a name, differing only in case. The match
		// is case-insensitive, so all three would resolve to the one seeded row
		// and overwrite it in turn. The import must be rejected naming all three,
		// and leave the row untouched.
		Long seededId = seedSorting(SHARED_SORTING_NAME);

		ConfigPackage pkg = new ConfigPackage(
			ConfigPackage.CURRENT_SCHEMA_VERSION, null, List.of(
				sortingNode("SORTING-SHARED-A", SHARED_SORTING_NAME),
				sortingNode("SORTING-SHARED-B", SHARED_SORTING_NAME.toUpperCase()),
				sortingNode("SORTING-SHARED-C", SHARED_SORTING_NAME.toLowerCase())));

		ImportReport report =
			configImporter.importConfig(TENANT_ID, pkg, ImportMode.OVERWRITE, false)
				.await().indefinitely();

		// 1. One blocking error names all three package entities
		assertFalse(report.applied());
		assertEquals(1, report.blockingErrors().size(),
			report.blockingErrors().toString());
		String error = report.blockingErrors().get(0);
		assertTrue(
			error.contains("SORTING-SHARED-A")
				&& error.contains("SORTING-SHARED-B")
				&& error.contains("SORTING-SHARED-C"),
			error);

		// 2. The seeded row is untouched
		assertEquals(SEEDED_SORTING_PRIORITY, loadSortingPriority(seededId));

		// 3. Clean up the sorting seeded by this method
		EntitiesUtils.removeEntity(seededId, sortingService, sessionFactory);
	}

	@Test
	void a_natural_key_shared_in_the_package_rejects_the_import_in_skip_mode() {
		// Three package sortings share a name, differing only in case, and none
		// exists in the tenant. SKIP still creates what is missing, so all three
		// would be created as duplicates. The import must be rejected naming all
		// three, and create nothing.
		List<String> names = List.of(
			SKIP_SORTING_NAME,
			SKIP_SORTING_NAME.toUpperCase(),
			SKIP_SORTING_NAME.toLowerCase());

		ConfigPackage pkg = new ConfigPackage(
			ConfigPackage.CURRENT_SCHEMA_VERSION, null, List.of(
				sortingNode("SORTING-SKIP-A", names.get(0)),
				sortingNode("SORTING-SKIP-B", names.get(1)),
				sortingNode("SORTING-SKIP-C", names.get(2))));

		ImportReport report =
			configImporter.importConfig(TENANT_ID, pkg, ImportMode.SKIP, false)
				.await().indefinitely();

		// 1. One blocking error names all three package entities
		assertFalse(report.applied());
		assertEquals(1, report.blockingErrors().size(),
			report.blockingErrors().toString());
		String error = report.blockingErrors().get(0);
		assertTrue(
			error.contains("SORTING-SKIP-A")
				&& error.contains("SORTING-SKIP-B")
				&& error.contains("SORTING-SKIP-C"),
			error);

		// 2. No sorting was created
		for (String name : names) {
			assertEquals(0, countByName("Sorting", name), name);
		}
	}

	@Test
	void a_package_entity_matching_several_tenant_rows_rejects_the_import() {
		// The tenant holds two sortings whose names differ only in case, which a
		// unique name constraint allows, so the case-insensitive match finds both
		// for the one package sorting. The import must be rejected naming both
		// rows, and leave them untouched.
		Long upperId = seedSorting(CASE_SORTING_NAME.toUpperCase());
		Long lowerId = seedSorting(CASE_SORTING_NAME.toLowerCase());

		ConfigPackage pkg = new ConfigPackage(
			ConfigPackage.CURRENT_SCHEMA_VERSION, null,
			List.of(sortingNode("SORTING-CASE", CASE_SORTING_NAME)));

		ImportReport report =
			configImporter.importConfig(TENANT_ID, pkg, ImportMode.OVERWRITE, false)
				.await().indefinitely();

		// 1. One blocking error names the package entity and both tenant rows
		assertFalse(report.applied());
		assertEquals(1, report.blockingErrors().size(),
			report.blockingErrors().toString());
		String error = report.blockingErrors().get(0);
		assertTrue(
			error.contains("SORTING-CASE")
				&& error.contains(String.valueOf(upperId))
				&& error.contains(String.valueOf(lowerId)),
			error);

		// 2. Both tenant rows are untouched
		assertEquals(SEEDED_SORTING_PRIORITY, loadSortingPriority(upperId));
		assertEquals(SEEDED_SORTING_PRIORITY, loadSortingPriority(lowerId));

		// 3. Clean up the sortings seeded by this method
		EntitiesUtils.removeEntity(upperId, sortingService, sessionFactory);
		EntitiesUtils.removeEntity(lowerId, sortingService, sessionFactory);
	}

	@Test
	void a_field_name_shared_under_one_doc_type_rejects_the_import() {
		// The doc type field key is its fieldName under its doc type. Two pairs
		// share a fieldName under an existing doc type, matched by its id, and
		// under a new one, matched by its handle; a third field has the same
		// fieldName under the other doc type. Each pair must be rejected on its
		// own, the parent keeping the third field apart. A dry-run plans like an
		// apply, so it must be rejected as well.
		ConfigPackage exported =
			configExporter.export(TENANT_ID).await().indefinitely();

		ConfigEntity existingDocType = exported.getEntities().stream()
			.filter(entity -> entity.getType() == ConfigEntityType.DOC_TYPE)
			.findFirst()
			.orElseThrow(() ->
				new IllegalStateException("the default tenant must have doc types"));
		String existingRef = existingDocType.getRef();

		ConfigEntity newDocType = new ConfigEntity(
			"DOC_TYPE-SHARED", ConfigEntityType.DOC_TYPE, DOC_TYPE_NAME,
			DocTypeDTO.builder().name(DOC_TYPE_NAME).build(),
			new LinkedHashMap<>(), null);

		ConfigPackage pkg = new ConfigPackage(
			ConfigPackage.CURRENT_SCHEMA_VERSION, null, List.of(
				existingDocType,
				newDocType,
				fieldNode("FIELD-EXISTING-A", existingRef),
				fieldNode("FIELD-EXISTING-B", existingRef),
				fieldNode("FIELD-NEW-A", "DOC_TYPE-SHARED"),
				fieldNode("FIELD-NEW-B", "DOC_TYPE-SHARED")));

		ImportReport report =
			configImporter.importConfig(TENANT_ID, pkg, ImportMode.SKIP, true)
				.await().indefinitely();

		// 1. One blocking error for each pair, naming only that pair
		assertFalse(report.applied());
		List<String> errors = report.blockingErrors();
		assertEquals(2, errors.size(), errors.toString());
		assertTrue(errors.stream().anyMatch(error ->
				error.contains("FIELD-EXISTING-A")
					&& error.contains("FIELD-EXISTING-B")
					&& !error.contains("FIELD-NEW")),
			errors.toString());
		assertTrue(errors.stream().anyMatch(error ->
				error.contains("FIELD-NEW-A")
					&& error.contains("FIELD-NEW-B")
					&& !error.contains("FIELD-EXISTING")),
			errors.toString());

		// 2. The dry-run wrote nothing
		assertEquals(0, countByName("DocTypeField", SHARED_FIELD_NAME));
	}

	@Test
	void a_query_parser_type_shared_under_one_search_config_rejects_the_import() {
		// The query parser key is its enum type under its search config. Two
		// parsers share the type, a third has another one. The pair must be
		// rejected, the third parser left out of the error.
		ConfigEntity searchConfig = new ConfigEntity(
			"SEARCH_CONFIG-SHARED", ConfigEntityType.SEARCH_CONFIG,
			SHARED_SEARCH_CONFIG_NAME,
			SearchConfigDTO.builder()
				.name(SHARED_SEARCH_CONFIG_NAME)
				.minScore(0f)
				.build(),
			new LinkedHashMap<>(), null);

		ConfigPackage pkg = new ConfigPackage(
			ConfigPackage.CURRENT_SCHEMA_VERSION, null, List.of(
				searchConfig,
				queryParserNode("PARSER-DATE-A", QueryParserType.DATE),
				queryParserNode("PARSER-DATE-B", QueryParserType.DATE),
				queryParserNode("PARSER-TEXT", QueryParserType.TEXT)));

		ImportReport report =
			configImporter.importConfig(TENANT_ID, pkg, ImportMode.SKIP, true)
				.await().indefinitely();

		// 1. One blocking error names the pair, not the third parser
		assertFalse(report.applied());
		List<String> errors = report.blockingErrors();
		assertEquals(1, errors.size(), errors.toString());
		String error = errors.get(0);
		assertTrue(
			error.contains("PARSER-DATE-A")
				&& error.contains("PARSER-DATE-B")
				&& !error.contains("PARSER-TEXT"),
			error);

		// 2. The dry-run wrote nothing
		assertEquals(0, countByName("SearchConfig", SHARED_SEARCH_CONFIG_NAME));
	}

	@Test
	void the_tenant_binding_is_rebound_and_the_virtual_host_preserved() {
		// After an import the destination TenantBinding must point at the imported
		// bucket and models (resolved from the package metadata) and keep its own
		// virtualHost (routing identity, never transferred).
		ConfigPackage pkg = configExporter.export(TENANT_ID).await().indefinitely();
		String virtualHostBefore = tenantBindingVirtualHost();

		ImportReport result =
			configImporter.importConfig(TENANT_ID, pkg, ImportMode.OVERWRITE, false)
				.await().indefinitely();

		Object[] binding = sessionFactory.withTransaction(TENANT_ID, (s, t) ->
			s.createQuery(
				"select tb.bucket.id, tb.embeddingModel.id, "
					+ "tb.largeLanguageModel.id, tb.virtualHost "
					+ "from TenantBinding tb where tb.id = 1", Object[].class)
				.getSingleResult()
		).await().indefinitely();

		var metadata = pkg.getMetadata();
		assertEquals(
			result.resolvedIds().get(metadata.getActiveBucketRef()), binding[0],
			"the tenant binding must reference the imported active bucket");
		if (metadata.getEnabledEmbeddingModelRef() != null) {
			assertEquals(
				result.resolvedIds().get(metadata.getEnabledEmbeddingModelRef()),
				binding[1],
				"the tenant binding must reference the imported embedding model");
		}
		if (metadata.getEnabledLargeLanguageModelRef() != null) {
			assertEquals(
				result.resolvedIds().get(metadata.getEnabledLargeLanguageModelRef()),
				binding[2],
				"the tenant binding must reference the imported LLM");
		}
		assertEquals(virtualHostBefore, binding[3],
			"the import must preserve the destination virtual host");
	}

	@Test
	void the_embedding_model_bound_to_the_tenant_is_switched_by_the_import() {
		// The binding already points at an embedding model and the package names
		// a different one: the rebind must move the binding, not fail.
		Long previousId = boundEmbeddingModelId();
		createEmbeddingModel(BOUND_EMBEDDING_MODEL_NAME);
		createEmbeddingModel(SWITCHED_EMBEDDING_MODEL_NAME);

		try {
			// 1. Bind the first model, then export a package that carries both
			Long boundId = embeddingModelId(BOUND_EMBEDDING_MODEL_NAME);
			Long switchedId = embeddingModelId(SWITCHED_EMBEDDING_MODEL_NAME);
			embeddingModelService.enable(boundId).await().indefinitely();
			assertEquals(boundId, boundEmbeddingModelId());

			ConfigPackage exported =
				configExporter.export(TENANT_ID).await().indefinitely();
			ConfigPackage pkg = withEnabledEmbeddingModel(
				exported, SWITCHED_EMBEDDING_MODEL_NAME);

			// 2. Import the package pointing at the second model
			configImporter.importConfig(TENANT_ID, pkg, ImportMode.SKIP, false)
				.await().indefinitely();

			assertEquals(switchedId, boundEmbeddingModelId(),
				"the tenant binding must reference the embedding model named by "
					+ "the package metadata");

			// 3. Importing the same package again leaves the binding as it is
			configImporter.importConfig(TENANT_ID, pkg, ImportMode.SKIP, false)
				.await().indefinitely();

			assertEquals(switchedId, boundEmbeddingModelId(),
				"a repeated import must keep the binding");
		}
		finally {
			// 4. Restore the binding, then remove what the test created
			restoreEmbeddingModelBinding(previousId);
			EntitiesUtils.removeEntity(
				SWITCHED_EMBEDDING_MODEL_NAME, embeddingModelService,
				sessionFactory);
			EntitiesUtils.removeEntity(
				BOUND_EMBEDDING_MODEL_NAME, embeddingModelService,
				sessionFactory);
		}
	}

	@Test
	void skip_keeps_the_existing_value_while_overwrite_replaces_it() {
		// Conflict semantics: an incoming entity that matches an existing one by name
		// but carries a different value. SKIP must leave the target untouched;
		// OVERWRITE must apply the incoming value.
		Long id = seedCharFilter(CONFLICT_CHAR_FILTER_NAME, "{\"mapping\":\"a=>b\"}");

		ConfigPackage pkg = configExporter.export(TENANT_ID).await().indefinitely();
		ConfigEntity original = pkg.getEntities().stream()
			.filter(entity -> entity.getType() == ConfigEntityType.CHAR_FILTER)
			.filter(entity -> CONFLICT_CHAR_FILTER_NAME.equals(entity.getKey()))
			.findFirst()
			.orElseThrow();
		ConfigEntity changed = new ConfigEntity(
			original.getRef(), original.getType(), original.getKey(),
			CharFilterDTO.builder()
				.name(CONFLICT_CHAR_FILTER_NAME)
				.jsonConfig("{\"mapping\":\"x=>y\"}")
				.build(),
			original.getReferences(), original.getRedactedFields());

		List<ConfigEntity> entities = new ArrayList<>(pkg.getEntities());
		entities.replaceAll(entity -> entity == original ? changed : entity);
		ConfigPackage augmented = new ConfigPackage(
			pkg.getSchemaVersion(), pkg.getMetadata(), entities);

		configImporter.importConfig(TENANT_ID, augmented, ImportMode.SKIP, false)
			.await().indefinitely();
		assertTrue(loadCharFilterJsonConfig(id).contains("a=>b"),
			"SKIP must keep the existing value on a name match");

		configImporter.importConfig(TENANT_ID, augmented, ImportMode.OVERWRITE, false)
			.await().indefinitely();
		assertTrue(loadCharFilterJsonConfig(id).contains("x=>y"),
			"OVERWRITE must apply the incoming value on a name match");

		EntitiesUtils.removeEntity(id, charFilterService, sessionFactory);
	}

	@Test
	void the_result_acl_config_round_trips_with_its_roles_and_visible_fields() {
		// 1. Seed a doc type with two fields and the configuration
		var docType = docTypeService.create(DocTypeDTO.builder()
				.name(ACL_DOC_TYPE_NAME)
				.build())
			.await().indefinitely();
		var title = addAclField(docType, ACL_TITLE_NAME, "resultAclImportTitle");
		var date = addAclField(docType, ACL_DATE_NAME, "resultAclImportDate");

		var seeded = resultAclConfigService.create(ResultAclConfigDTO.builder()
				.name(ResultAclConfig.DEFAULT_NAME)
				.enabled(true)
				.superUserRoles(List.of("auditor", "legal"))
				.visibleFieldIds(Set.of(title.getId(), date.getId()))
				.build())
			.await().indefinitely();

		// 2. The export carries the values and the visible fields as references
		ConfigPackage pkg = configExporter.export(TENANT_ID).await().indefinitely();
		ConfigEntity exported = pkg.getEntities().stream()
			.filter(entity -> entity.getType() == ConfigEntityType.RESULT_ACL_CONFIG)
			.findFirst()
			.orElseThrow();
		var exportedAttributes = (ResultAclConfigDTO) exported.getAttributes();

		assertEquals(ResultAclConfig.DEFAULT_NAME, exported.getKey());
		assertTrue(exportedAttributes.getEnabled());
		assertEquals(List.of("auditor", "legal"), exportedAttributes.getSuperUserRoles());
		assertEquals(2, exported.getReferences().get("visibleFields").size());

		// 3. Without a configuration in the tenant the import creates it
		EntitiesUtils.removeEntity(seeded.getId(), resultAclConfigService, sessionFactory);
		assertNull(resultAclConfigService.findCurrent().await().indefinitely());

		configImporter.importConfig(TENANT_ID, pkg, ImportMode.SKIP, false)
			.await().indefinitely();

		assertResultAclConfig(
			true, List.of("auditor", "legal"), Set.of(title.getId(), date.getId()));

		// 4. With a changed configuration the overwrite restores the exported one
		var created = resultAclConfigService.findCurrent().await().indefinitely();
		resultAclConfigService.update(created.getId(), ResultAclConfigDTO.builder()
				.name(ResultAclConfig.DEFAULT_NAME)
				.superUserRoles(List.of("other"))
				.visibleFieldIds(Set.of(title.getId()))
				.build())
			.await().indefinitely();

		configImporter.importConfig(TENANT_ID, pkg, ImportMode.OVERWRITE, false)
			.await().indefinitely();

		assertResultAclConfig(
			true, List.of("auditor", "legal"), Set.of(title.getId(), date.getId()));
		assertEquals(1, countByName("ResultAclConfig", ResultAclConfig.DEFAULT_NAME),
			"the import must overwrite the configuration, not duplicate it");

		// Created in this method: remove the configuration before the doc type,
		// which deletes its fields.
		EntitiesUtils.removeEntity(
			resultAclConfigService.findCurrent().await().indefinitely(),
			resultAclConfigService,
			sessionFactory);
		docTypeService.deleteById(docType.getId()).await().indefinitely();
	}

	private DocTypeField addAclField(DocType docType, String name, String fieldName) {
		return docTypeService.addDocTypeField(
				docType.getId(),
				DocTypeFieldDTO.builder()
					.name(name)
					.fieldName(fieldName)
					.fieldType(FieldType.TEXT)
					.build())
			.await().indefinitely()
			.right;
	}

	private void assertResultAclConfig(
		boolean enabled, List<String> roles, Set<Long> visibleFieldIds) {

		var current = resultAclConfigService.findCurrent().await().indefinitely();
		var currentVisibleFieldIds = resultAclConfigService
			.getVisibleFields(current.getId())
			.await().indefinitely()
			.stream()
			.map(DocTypeField::getId)
			.collect(Collectors.toSet());

		assertEquals(enabled, current.isEnabled());
		assertEquals(roles, ResultAclConfig.toRoleList(current.getSuperUserRoles()));
		assertEquals(visibleFieldIds, currentVisibleFieldIds);
	}

	private static ConfigEntity charFilterNode(String ref, String name) {
		return new ConfigEntity(
			ref, ConfigEntityType.CHAR_FILTER, name,
			CharFilterDTO.builder().name(name).type("html_strip").build(),
			new LinkedHashMap<>(), null);
	}

	private static ConfigEntity sortingNode(String ref, String name) {
		return new ConfigEntity(
			ref, ConfigEntityType.SORTING, name,
			SortingDTO.builder()
				.name(name)
				.priority(IMPORTED_SORTING_PRIORITY)
				.type(Sorting.SortingType.ASC)
				.build(),
			new LinkedHashMap<>(), null);
	}

	private static ConfigEntity fieldNode(String ref, String docTypeRef) {
		Map<String, List<String>> refs = new LinkedHashMap<>();
		refs.put("docType", List.of(docTypeRef));

		return new ConfigEntity(
			ref, ConfigEntityType.DOC_TYPE_FIELD, SHARED_FIELD_NAME,
			DocTypeFieldDTO.builder()
				.name(SHARED_FIELD_NAME)
				.fieldName(SHARED_FIELD_NAME)
				.fieldType(FieldType.TEXT)
				.build(),
			refs, null);
	}

	private static ConfigEntity queryParserNode(String ref, QueryParserType type) {
		Map<String, List<String>> refs = new LinkedHashMap<>();
		refs.put("searchConfig", List.of("SEARCH_CONFIG-SHARED"));

		return new ConfigEntity(
			ref, ConfigEntityType.QUERY_PARSER_CONFIG, ref,
			QueryParserConfigDTO.builder()
				.name(ref)
				.description(ref)
				.type(type.name())
				.build(),
			refs, null);
	}

	private Long seedSorting(String name) {
		return sessionFactory.withTransaction(TENANT_ID, (s, t) -> {
			Sorting sorting = new Sorting();
			sorting.setName(name);
			sorting.setPriority(SEEDED_SORTING_PRIORITY);
			sorting.setType(Sorting.SortingType.ASC);
			return s.persist(sorting).call(s::flush).replaceWith(sorting);
		}).await().indefinitely().getId();
	}

	private Float loadSortingPriority(Long id) {
		return sessionFactory.withTransaction(TENANT_ID, (s, t) ->
			s.find(Sorting.class, id).map(Sorting::getPriority)
		).await().indefinitely();
	}

	private long countCharFilterByName(String name) {
		return sessionFactory.withTransaction(TENANT_ID, (s, t) ->
			s.createQuery(
				"select count(c) from CharFilter c where c.name = :n", Long.class)
				.setParameter("n", name)
				.getSingleResult()
		).await().indefinitely();
	}

	private String tenantBindingVirtualHost() {
		return sessionFactory.withTransaction(TENANT_ID, (s, t) ->
			s.createQuery(
				"select tb.virtualHost from TenantBinding tb where tb.id = 1",
				String.class).getSingleResult()
		).await().indefinitely();
	}

	@Test
	void dry_run_previews_a_creation_then_apply_writes_it() {
		// A brand new char filter carrying a redacted secret, appended to a full
		// round-trip package. The dry-run must plan its creation and flag the
		// secret to re-enter, yet write nothing; the apply must then persist it.
		ConfigPackage pkg = configExporter.export(TENANT_ID).await().indefinitely();

		ConfigEntity newCharFilter = new ConfigEntity(
			"CHAR_FILTER-DRYRUN",
			ConfigEntityType.CHAR_FILTER,
			DRYRUN_CHAR_FILTER_NAME,
			CharFilterDTO.builder()
				.name(DRYRUN_CHAR_FILTER_NAME)
				.type("html_strip")
				.jsonConfig("{\"password\":\"" + ConfigRedactor.PLACEHOLDER + "\"}")
				.build(),
			new LinkedHashMap<>(),
			List.of("jsonConfig.password"));

		List<ConfigEntity> entities = new ArrayList<>(pkg.getEntities());
		entities.add(newCharFilter);
		ConfigPackage augmented = new ConfigPackage(
			pkg.getSchemaVersion(), pkg.getMetadata(), entities);

		// 1. Dry-run: previews the creation, flags the secret, writes nothing
		ImportReport preview =
			configImporter.importConfig(TENANT_ID, augmented, ImportMode.SKIP, true)
				.await().indefinitely();

		assertTrue(preview.dryRun());
		assertFalse(preview.applied());
		assertEquals(1, preview.created(),
			"only the appended char filter is new; the round-trip is skipped");
		assertTrue(preview.resolvedIds().isEmpty(), "dry-run resolves no ids");
		assertTrue(
			preview.secretsToReenter().stream().anyMatch(secret ->
				"CHAR_FILTER-DRYRUN".equals(secret.ref())
					&& secret.fields().contains("jsonConfig.password")),
			"the created entity's redacted secret must be flagged to re-enter");
		assertEquals(0, countByName("CharFilter", DRYRUN_CHAR_FILTER_NAME),
			"dry-run must not create the char filter");

		// 2. Apply: persists the creation and resolves its id
		ImportReport applied =
			configImporter.importConfig(TENANT_ID, augmented, ImportMode.SKIP, false)
				.await().indefinitely();

		assertFalse(applied.dryRun());
		assertTrue(applied.applied());
		assertEquals(1, applied.created());
		Long id = applied.resolvedIds().get("CHAR_FILTER-DRYRUN");
		assertNotNull(id, "apply must create the char filter and resolve its id");
		assertEquals(1, countByName("CharFilter", DRYRUN_CHAR_FILTER_NAME));

		// 3. Clean up the char filter created by this method
		EntitiesUtils.removeEntity(id, charFilterService, sessionFactory);
	}

	@Test
	void dry_run_reports_a_missing_reference() {
		// A field pointing at a doc type absent from the package: the dangling edge
		// a shallow export leaves behind. The report must surface it, and the
		// dry-run must write nothing.
		Map<String, List<String>> fieldRefs = new LinkedHashMap<>();
		fieldRefs.put("docType", List.of("DOC_TYPE-MISSING"));

		ConfigEntity danglingField = new ConfigEntity(
			"DOC_TYPE_FIELD-DANGLING",
			ConfigEntityType.DOC_TYPE_FIELD,
			DANGLING_FIELD_NAME,
			DocTypeFieldDTO.builder()
				.name(DANGLING_FIELD_NAME)
				.fieldName(DANGLING_FIELD_NAME + "-fn")
				.fieldType(FieldType.TEXT)
				.build(),
			fieldRefs,
			null);

		ConfigPackage pkg = new ConfigPackage(
			ConfigPackage.CURRENT_SCHEMA_VERSION, null, List.of(danglingField));

		ImportReport report =
			configImporter.importConfig(TENANT_ID, pkg, ImportMode.SKIP, true)
				.await().indefinitely();

		// 1. The dangling edge is reported
		assertTrue(
			report.missingReferences().stream().anyMatch(missing ->
				"DOC_TYPE_FIELD-DANGLING".equals(missing.fromRef())
					&& "docType".equals(missing.relationship())
					&& "DOC_TYPE-MISSING".equals(missing.targetHandle())),
			"the reference to the absent doc type must be reported as missing");

		// 2. The dry-run wrote nothing
		assertFalse(report.applied());
		assertEquals(0, countByName("DocTypeField", DANGLING_FIELD_NAME));
	}

	@Test
	void skip_leaves_the_joins_of_an_existing_parent_untouched() {
		// A join follows the action of its parent (the pipeline, the plugin
		// driver). Both parents exist, so SKIP must neither rewrite an existing
		// join nor add a missing one, in the preview as in the apply.

		// 1. Seed both joins, then export them carrying different values
		SeededJoins joins =
			seedJoins(SKIP_JOINS_PIPELINE_NAME, 1.0f, UserField.USERNAME);
		ConfigPackage pkg = withJoinValues(
			configExporter.export(TENANT_ID).await().indefinitely(),
			joins, 5.0f, UserField.ROLES);

		// 2. Joins present: SKIP keeps their current values
		ImportReport present = previewThenApply(pkg, ImportMode.SKIP);

		assertEquals(0, present.created());
		assertEquals(0, present.overwritten(), "SKIP must not rewrite a join");
		assertEquals(
			PlannedAction.Action.SKIP,
			actionOf(present, joins.enrichPipelineItemRef()));
		assertEquals(
			PlannedAction.Action.SKIP, actionOf(present, joins.aclMappingRef()));
		assertEquals(1.0f, loadWeight(joins.pipelineId(), joins.enrichItemId()));
		assertEquals(
			UserField.USERNAME,
			loadUserField(joins.pluginDriverId(), joins.docTypeFieldId()));

		// 3. Joins absent: SKIP does not add them to the existing parents
		removeJoinRows(joins);
		ImportReport absent = previewThenApply(pkg, ImportMode.SKIP);

		assertEquals(0, absent.created(),
			"SKIP must not add a join to an existing parent");
		assertNull(loadWeight(joins.pipelineId(), joins.enrichItemId()));
		assertNull(loadUserField(joins.pluginDriverId(), joins.docTypeFieldId()));

		// 4. Clean up the pipeline created by this method
		EntitiesUtils.removeEntity(
			joins.pipelineId(), enrichPipelineService, sessionFactory);
	}

	@Test
	void overwrite_rewrites_existing_joins_and_creates_missing_ones() {
		// 1. Seed both joins, then export them carrying different values
		SeededJoins joins =
			seedJoins(OVERWRITE_JOINS_PIPELINE_NAME, 1.0f, UserField.USERNAME);
		ConfigPackage pkg = withJoinValues(
			configExporter.export(TENANT_ID).await().indefinitely(),
			joins, 5.0f, UserField.ROLES);

		// 2. Joins present: OVERWRITE applies the package values
		ImportReport present = previewThenApply(pkg, ImportMode.OVERWRITE);

		assertEquals(
			PlannedAction.Action.OVERWRITE,
			actionOf(present, joins.enrichPipelineItemRef()));
		assertEquals(
			PlannedAction.Action.OVERWRITE,
			actionOf(present, joins.aclMappingRef()));
		assertEquals(5.0f, loadWeight(joins.pipelineId(), joins.enrichItemId()));
		assertEquals(
			UserField.ROLES,
			loadUserField(joins.pluginDriverId(), joins.docTypeFieldId()));

		// 3. Joins absent: OVERWRITE creates them with the package values
		removeJoinRows(joins);
		ImportReport absent = previewThenApply(pkg, ImportMode.OVERWRITE);

		assertEquals(2, absent.created(), "only the two joins are missing");
		assertEquals(
			PlannedAction.Action.CREATE,
			actionOf(absent, joins.enrichPipelineItemRef()));
		assertEquals(
			PlannedAction.Action.CREATE, actionOf(absent, joins.aclMappingRef()));
		assertEquals(5.0f, loadWeight(joins.pipelineId(), joins.enrichItemId()));
		assertEquals(
			UserField.ROLES,
			loadUserField(joins.pluginDriverId(), joins.docTypeFieldId()));

		// 4. Clean up the joins, then the pipeline created by this method
		removeJoinRows(joins);
		EntitiesUtils.removeEntity(
			joins.pipelineId(), enrichPipelineService, sessionFactory);
	}

	@Test
	void a_join_with_an_endpoint_outside_the_package_is_skipped() {
		// A join whose endpoints are not in the package cannot be applied: it is
		// planned as SKIP and its dangling edges are reported.
		Map<String, List<String>> refs = new LinkedHashMap<>();
		refs.put("pluginDriver", List.of("PLUGIN_DRIVER-MISSING"));
		refs.put("docTypeField", List.of("DOC_TYPE_FIELD-MISSING"));

		ConfigEntity danglingMapping = new ConfigEntity(
			"ACL_MAPPING-MISSING",
			ConfigEntityType.ACL_MAPPING,
			null,
			new AclMappingRepresentation(UserField.ROLES),
			refs,
			null);

		ConfigPackage pkg = new ConfigPackage(
			ConfigPackage.CURRENT_SCHEMA_VERSION, null, List.of(danglingMapping));
		long mappingsBefore = count(COUNT_ACL_MAPPING_ROWS);

		// 1. Preview and apply both skip the join
		ImportReport report = previewThenApply(pkg, ImportMode.OVERWRITE);

		assertEquals(1, report.skipped());
		assertEquals(
			PlannedAction.Action.SKIP, actionOf(report, "ACL_MAPPING-MISSING"));

		// 2. Both dangling edges are reported, and nothing is written
		assertEquals(
			2,
			report.missingReferences().stream()
				.filter(missing -> "ACL_MAPPING-MISSING".equals(missing.fromRef()))
				.count());
		assertEquals(mappingsBefore, count(COUNT_ACL_MAPPING_ROWS));
	}

	@Test
	void the_join_of_a_created_parent_is_created() {
		// A new pipeline joined to an existing enrich item: the parent is created,
		// so its join is created too, even in SKIP, after both endpoints exist.
		ConfigPackage pkg = configExporter.export(TENANT_ID).await().indefinitely();

		String enrichItemRef = pkg.getEntities().stream()
			.filter(entity -> entity.getType() == ConfigEntityType.ENRICH_ITEM)
			.map(ConfigEntity::getRef)
			.findFirst()
			.orElseThrow(() ->
				new IllegalStateException("the test tenant must have enrich items"));

		ConfigEntity newPipeline = new ConfigEntity(
			"ENRICH_PIPELINE-NEW",
			ConfigEntityType.ENRICH_PIPELINE,
			CREATED_PIPELINE_NAME,
			EnrichPipelineDTO.builder().name(CREATED_PIPELINE_NAME).build(),
			new LinkedHashMap<>(),
			null);

		Map<String, List<String>> itemRefs = new LinkedHashMap<>();
		itemRefs.put("enrichPipeline", List.of("ENRICH_PIPELINE-NEW"));
		itemRefs.put("enrichItem", List.of(enrichItemRef));

		ConfigEntity newItem = new ConfigEntity(
			"ENRICH_PIPELINE_ITEM-NEW",
			ConfigEntityType.ENRICH_PIPELINE_ITEM,
			null,
			new EnrichPipelineItemRepresentation(2.0f),
			itemRefs,
			null);

		List<ConfigEntity> entities = new ArrayList<>(pkg.getEntities());
		entities.add(newPipeline);
		entities.add(newItem);
		ConfigPackage augmented = new ConfigPackage(
			pkg.getSchemaVersion(), pkg.getMetadata(), entities);

		// 1. Preview and apply both create the pipeline and its join
		ImportReport report = previewThenApply(augmented, ImportMode.SKIP);

		assertEquals(2, report.created());
		assertEquals(
			PlannedAction.Action.CREATE,
			actionOf(report, "ENRICH_PIPELINE_ITEM-NEW"));

		// 2. The join row exists with the package value
		Long pipelineId = report.resolvedIds().get("ENRICH_PIPELINE-NEW");
		Long enrichItemId = report.resolvedIds().get(enrichItemRef);
		assertNotNull(pipelineId, "the new pipeline must have been created");
		assertEquals(2.0f, loadWeight(pipelineId, enrichItemId));

		// 3. Clean up the join, then the pipeline created by this method
		removeEnrichPipelineItem(pipelineId, enrichItemId);
		EntitiesUtils.removeEntity(pipelineId, enrichPipelineService, sessionFactory);
	}

	@Test
	void an_older_export_with_the_multimodal_flag_is_still_read()
		throws JsonProcessingException {

		// an embedding model exported when the flag was still in the schema
		String json = """
			{
				"ref": "EMBEDDING_MODEL-OLD",
				"type": "EMBEDDING_MODEL",
				"key": "%s",
				"attributes": {
					"name": "%s",
					"vectorSize": 1024,
					"multimodal": true
				}
			}
			""".formatted(OLD_EMBEDDING_MODEL_NAME, OLD_EMBEDDING_MODEL_NAME);

		// the request body is read by the same mapper
		ConfigEntity entity = objectMapper.readValue(json, ConfigEntity.class);

		// the flag is dropped, the other attributes are kept
		EmbeddingModelDTO dto =
			assertInstanceOf(EmbeddingModelDTO.class, entity.getAttributes());
		assertEquals(OLD_EMBEDDING_MODEL_NAME, dto.getName());
		assertEquals(1024, dto.getVectorSize());
	}

	@Test
	void overwrite_keeps_a_to_many_whose_references_do_not_resolve() {
		// A shallow package carries an existing autocomplete but not its fields:
		// the handle that cannot resolve means "not carried", not "removed", so
		// the collection survives the overwrite while the scalars are applied.

		// 1. An autocomplete with two fields
		long sampleTextFieldId = EntitiesUtils.getSampleTextDocTypeFieldId(
			docTypeFieldService, sessionFactory);
		Long fieldOneId = EntitiesUtils.createSubField(
			sampleTextFieldId,
			searchAsYouTypeField(UNRESOLVED_FIELD_ONE_NAME, "sample.unresolvedone"),
			docTypeFieldService).getId();
		Long fieldTwoId = EntitiesUtils.createSubField(
			sampleTextFieldId,
			searchAsYouTypeField(UNRESOLVED_FIELD_TWO_NAME, "sample.unresolvedtwo"),
			docTypeFieldService).getId();
		EntitiesUtils.createEntity(
			AutocompleteDTO.builder()
				.name(UNRESOLVED_AUTOCOMPLETE_NAME)
				.fieldIds(Set.of(fieldOneId, fieldTwoId))
				.build(),
			autocompleteService, sessionFactory);
		Integer resultSizeBefore = EntitiesUtils.getAutocomplete(
			UNRESOLVED_AUTOCOMPLETE_NAME, autocompleteService, sessionFactory)
			.getResultSize();

		Map<String, List<String>> refs = new LinkedHashMap<>();
		refs.put("fields", List.of("DOC_TYPE_FIELD-MISSING"));
		ConfigEntity shallow = new ConfigEntity(
			"AUTOCOMPLETE-SHALLOW",
			ConfigEntityType.AUTOCOMPLETE,
			UNRESOLVED_AUTOCOMPLETE_NAME,
			AutocompleteDTO.builder()
				.name(UNRESOLVED_AUTOCOMPLETE_NAME)
				.resultSize(resultSizeBefore + 1)
				.build(),
			refs,
			null);
		ConfigPackage pkg = new ConfigPackage(
			ConfigPackage.CURRENT_SCHEMA_VERSION, null, List.of(shallow));

		// 2. SKIP leaves the autocomplete untouched
		configImporter.importConfig(TENANT_ID, pkg, ImportMode.SKIP, false)
			.await().indefinitely();

		Autocomplete skipped = EntitiesUtils.getAutocomplete(
			UNRESOLVED_AUTOCOMPLETE_NAME, autocompleteService, sessionFactory);
		assertEquals(resultSizeBefore, skipped.getResultSize());
		assertEquals(Set.of(fieldOneId, fieldTwoId), idsOf(skipped.getFields()));

		// 3. OVERWRITE applies the scalars and keeps the fields
		ImportReport report =
			configImporter.importConfig(TENANT_ID, pkg, ImportMode.OVERWRITE, false)
				.await().indefinitely();

		assertTrue(report.applied());
		assertTrue(
			report.missingReferences().stream().anyMatch(missing ->
				"AUTOCOMPLETE-SHALLOW".equals(missing.fromRef())
					&& "fields".equals(missing.relationship())
					&& "DOC_TYPE_FIELD-MISSING".equals(missing.targetHandle())),
			"the unresolved field must be reported as missing");

		Autocomplete overwritten = EntitiesUtils.getAutocomplete(
			UNRESOLVED_AUTOCOMPLETE_NAME, autocompleteService, sessionFactory);
		assertEquals(resultSizeBefore + 1, overwritten.getResultSize());
		assertEquals(
			Set.of(fieldOneId, fieldTwoId), idsOf(overwritten.getFields()),
			"an unresolved reference must not shrink the collection");

		// 4. Clean up the autocomplete, then its fields
		EntitiesUtils.removeEntity(
			UNRESOLVED_AUTOCOMPLETE_NAME, autocompleteService, sessionFactory);
		EntitiesUtils.removeEntity(fieldOneId, docTypeFieldService, sessionFactory);
		EntitiesUtils.removeEntity(fieldTwoId, docTypeFieldService, sessionFactory);
	}

	@Test
	void overwrite_keeps_the_languages_of_a_shallow_bucket() {
		// The same on a collection with no non-empty constraint: nothing would
		// fail there, so an emptied collection would go unnoticed.

		// 1. A bucket bound to two languages of the tenant
		EntitiesUtils.createBucket(
			SHALLOW_LANGUAGES_BUCKET_NAME, bucketService, sessionFactory);
		Long bucketId = EntitiesUtils.getEntity(
			SHALLOW_LANGUAGES_BUCKET_NAME, bucketService, sessionFactory).getId();
		List<Long> languageIds = firstIds("Language", 2);
		for (Long languageId : languageIds) {
			bucketService.addLanguage(bucketId, languageId).await().indefinitely();
		}

		// 2. Overwrite from a package that does not carry the languages
		Map<String, List<String>> refs = new LinkedHashMap<>();
		refs.put(
			"availableLanguages",
			List.of("LANGUAGE-MISSING-1", "LANGUAGE-MISSING-2"));
		ConfigPackage pkg = new ConfigPackage(
			ConfigPackage.CURRENT_SCHEMA_VERSION, null,
			List.of(bucketNode(
				"BUCKET-SHALLOW", SHALLOW_LANGUAGES_BUCKET_NAME, refs)));

		configImporter.importConfig(TENANT_ID, pkg, ImportMode.OVERWRITE, false)
			.await().indefinitely();

		// 3. Both languages are still bound
		assertEquals(
			Set.copyOf(languageIds), bucketLanguageIds(bucketId),
			"an unresolved reference must not unbind the languages");

		// 4. Clean up the bucket
		removeBucket(SHALLOW_LANGUAGES_BUCKET_NAME);
	}

	@Test
	void overwrite_replaces_a_fully_resolved_to_many_with_its_removals() {
		// A collection the package carries in full is replaced: a link removed at
		// the source is removed at the destination too.

		// 1. A bucket with two tabs
		Long bucketId = seedBucketWithTabs(REPLACED_TABS_BUCKET_NAME);
		String firstTabName = tabName(REPLACED_TABS_BUCKET_NAME, 1);

		// 2. Overwrite from a package that carries only the first tab
		Map<String, List<String>> refs = new LinkedHashMap<>();
		refs.put("tabs", List.of("TAB-FIRST"));
		ConfigPackage pkg = new ConfigPackage(
			ConfigPackage.CURRENT_SCHEMA_VERSION, null,
			List.of(
				tabNode("TAB-FIRST", firstTabName),
				bucketNode("BUCKET-TABS", REPLACED_TABS_BUCKET_NAME, refs)));

		configImporter.importConfig(TENANT_ID, pkg, ImportMode.OVERWRITE, false)
			.await().indefinitely();

		// 3. Only the first tab is left
		assertEquals(Set.of(firstTabName), bucketTabNames(bucketId));

		// 4. Clean up the bucket and its tabs
		removeBucketWithTabs(REPLACED_TABS_BUCKET_NAME);
	}

	@Test
	void overwrite_keeps_a_partially_resolved_to_many() {
		// A hand-crafted package where only one of the two tabs resolves: the
		// collection is not carried in full, so it is left as it is.

		// 1. A bucket with two tabs
		Long bucketId = seedBucketWithTabs(PARTIAL_TABS_BUCKET_NAME);
		String firstTabName = tabName(PARTIAL_TABS_BUCKET_NAME, 1);

		// 2. Overwrite from a package where the second tab does not resolve
		Map<String, List<String>> refs = new LinkedHashMap<>();
		refs.put("tabs", List.of("TAB-FIRST", "TAB-MISSING"));
		ConfigPackage pkg = new ConfigPackage(
			ConfigPackage.CURRENT_SCHEMA_VERSION, null,
			List.of(
				tabNode("TAB-FIRST", firstTabName),
				bucketNode("BUCKET-TABS", PARTIAL_TABS_BUCKET_NAME, refs)));

		configImporter.importConfig(TENANT_ID, pkg, ImportMode.OVERWRITE, false)
			.await().indefinitely();

		// 3. Both tabs are still bound
		assertEquals(
			Set.of(firstTabName, tabName(PARTIAL_TABS_BUCKET_NAME, 2)),
			bucketTabNames(bucketId));

		// 4. Clean up the bucket and its tabs
		removeBucketWithTabs(PARTIAL_TABS_BUCKET_NAME);
	}

	@Test
	void overwrite_to_a_non_custom_type_drops_the_analyzer_parts() {
		// An analyzer that is standard at the source carries no references, so the
		// overwrite alone would keep the parts it has at the destination: only a
		// custom analyzer can have them, so they are dropped.

		// 1. A custom analyzer with a tokenizer, a char filter and a token filter
		Long analyzerId = seedCustomAnalyzerWithParts(TO_STANDARD_ANALYZER_NAME);

		// 2. Overwrite from a package where the analyzer is standard
		ConfigPackage pkg = new ConfigPackage(
			ConfigPackage.CURRENT_SCHEMA_VERSION, null,
			List.of(analyzerNode(
				"ANALYZER-TO-STANDARD", TO_STANDARD_ANALYZER_NAME, "standard",
				new LinkedHashMap<>())));

		ImportReport report = configImporter
			.importConfig(TENANT_ID, pkg, ImportMode.OVERWRITE, false)
			.await().indefinitely();

		// 3. The analyzer is standard and has no parts left
		assertTrue(report.applied());
		Analyzer analyzer = loadAnalyzerWithParts(analyzerId);
		assertEquals("standard", analyzer.getType());
		assertNull(analyzer.getTokenizer());
		assertTrue(analyzer.getCharFilters().isEmpty());
		assertTrue(analyzer.getTokenFilters().isEmpty());

		// 4. Clean up the analyzer and its former parts
		removeAnalyzerWithParts(TO_STANDARD_ANALYZER_NAME);
	}

	@Test
	void a_non_custom_analyzer_is_created_without_its_parts() {
		// A hand-crafted package (or one exported before the parts were limited to
		// custom analyzers) gives a standard analyzer a char filter: the analyzer
		// is created without it, and the report says so.

		// 1. A package with a char filter and a standard analyzer that uses it
		Map<String, List<String>> refs = new LinkedHashMap<>();
		refs.put("charFilters", List.of("CHAR_FILTER-STANDARD"));
		ConfigPackage pkg = new ConfigPackage(
			ConfigPackage.CURRENT_SCHEMA_VERSION, null,
			List.of(
				charFilterNode(
					"CHAR_FILTER-STANDARD", STANDARD_ANALYZER_CHAR_FILTER_NAME),
				analyzerNode(
					"ANALYZER-STANDARD", STANDARD_ANALYZER_NAME, "standard", refs)));

		// 2. The preview and the apply both report the dropped parts
		ImportReport preview = configImporter
			.importConfig(TENANT_ID, pkg, ImportMode.SKIP, true)
			.await().indefinitely();
		ImportReport applied = configImporter
			.importConfig(TENANT_ID, pkg, ImportMode.SKIP, false)
			.await().indefinitely();

		for (ImportReport report : List.of(preview, applied)) {
			assertTrue(report.blockingErrors().isEmpty());
			assertTrue(
				report.warnings().stream().anyMatch(warning ->
					warning.contains(STANDARD_ANALYZER_NAME)
						&& warning.contains("standard")),
				"the dropped parts must be reported: " + report.warnings());
		}

		// 3. The analyzer is created without the char filter
		Analyzer analyzer = loadAnalyzerWithParts(
			EntitiesUtils.getEntity(
				STANDARD_ANALYZER_NAME, analyzerService, sessionFactory).getId());
		assertTrue(analyzer.getCharFilters().isEmpty());

		// 4. Clean up the analyzer and the char filter
		EntitiesUtils.removeEntity(
			STANDARD_ANALYZER_NAME, analyzerService, sessionFactory);
		EntitiesUtils.removeEntity(
			STANDARD_ANALYZER_CHAR_FILTER_NAME, charFilterService, sessionFactory);
	}

	@Test
	void an_analyzer_whose_json_config_declares_another_type_is_blocked() {
		// OpenSearch takes the type of an analyzer from its jsonConfig: written as
		// standard with a custom jsonConfig, the analyzer would lose its parts and
		// OpenSearch would refuse it as a custom analyzer without a tokenizer.

		// 1. A custom analyzer with a tokenizer, a char filter and a token filter
		Long analyzerId = seedCustomAnalyzerWithParts(OTHER_TYPE_ANALYZER_NAME);

		// 2. Overwrite from a package where only the type is standard
		ConfigPackage pkg = new ConfigPackage(
			ConfigPackage.CURRENT_SCHEMA_VERSION, null,
			List.of(analyzerNode(
				"ANALYZER-OTHER-TYPE", OTHER_TYPE_ANALYZER_NAME, "standard",
				"{\"type\":\"custom\"}", new LinkedHashMap<>())));

		ImportReport report = configImporter
			.importConfig(TENANT_ID, pkg, ImportMode.OVERWRITE, false)
			.await().indefinitely();

		// 3. The import is blocked, and the analyzer keeps type and parts
		assertFalse(report.applied());
		assertTrue(
			report.blockingErrors().stream().anyMatch(error ->
				error.contains(OTHER_TYPE_ANALYZER_NAME) && error.contains("jsonConfig")),
			"the jsonConfig must be reported: " + report.blockingErrors());
		Analyzer analyzer = loadAnalyzerWithParts(analyzerId);
		assertEquals("custom", analyzer.getType());
		assertNotNull(analyzer.getTokenizer());
		assertFalse(analyzer.getCharFilters().isEmpty());
		assertFalse(analyzer.getTokenFilters().isEmpty());

		// 4. Clean up the analyzer and its parts
		removeAnalyzerWithParts(OTHER_TYPE_ANALYZER_NAME);
	}

	@Test
	void a_json_config_without_type_takes_the_type_of_its_analyzer() {
		// A package exported before the type was required in the jsonConfig: the
		// analyzer is custom, but its jsonConfig is null. The type is declared
		// once, so the import completes the jsonConfig instead of blocking.

		// 1. A custom analyzer with a tokenizer, a char filter and a token filter
		Long analyzerId = seedCustomAnalyzerWithParts(UNTYPED_CONFIG_ANALYZER_NAME);

		// 2. Overwrite from a package where the jsonConfig is null
		ConfigPackage pkg = new ConfigPackage(
			ConfigPackage.CURRENT_SCHEMA_VERSION, null,
			List.of(analyzerNode(
				"ANALYZER-UNTYPED-CONFIG", UNTYPED_CONFIG_ANALYZER_NAME, "custom",
				null, new LinkedHashMap<>())));

		ImportReport preview = configImporter
			.importConfig(TENANT_ID, pkg, ImportMode.OVERWRITE, true)
			.await().indefinitely();
		ImportReport applied = configImporter
			.importConfig(TENANT_ID, pkg, ImportMode.OVERWRITE, false)
			.await().indefinitely();

		// 3. The preview and the apply both report the completed jsonConfig
		for (ImportReport report : List.of(preview, applied)) {
			assertTrue(report.blockingErrors().isEmpty(), report.blockingErrors()::toString);
			assertTrue(
				report.warnings().stream().anyMatch(warning ->
					warning.contains(UNTYPED_CONFIG_ANALYZER_NAME)
						&& warning.contains("jsonConfig")),
				"the completed jsonConfig must be reported: " + report.warnings());
		}

		// 4. The analyzer declares its type in the jsonConfig and keeps its parts
		assertTrue(applied.applied());
		Analyzer analyzer = loadAnalyzerWithParts(analyzerId);
		assertEquals("custom", analyzer.getType());
		assertTrue(AnalyzerService.declaresType("custom", analyzer.getJsonConfig()));
		assertNotNull(analyzer.getTokenizer());
		assertFalse(analyzer.getCharFilters().isEmpty());
		assertFalse(analyzer.getTokenFilters().isEmpty());

		// 5. Clean up the analyzer and its parts
		removeAnalyzerWithParts(UNTYPED_CONFIG_ANALYZER_NAME);
	}

	@Test
	void an_analyzer_without_type_takes_the_type_of_its_json_config() {
		// The type column was left empty while the jsonConfig declares the type:
		// the import takes the type from the jsonConfig.

		// 1. A package with an analyzer whose type is empty
		ConfigPackage pkg = new ConfigPackage(
			ConfigPackage.CURRENT_SCHEMA_VERSION, null,
			List.of(analyzerNode(
				"ANALYZER-UNTYPED", UNTYPED_ANALYZER_NAME, "",
				"{\"type\":\"standard\",\"max_token_length\":5}",
				new LinkedHashMap<>())));

		ImportReport report = configImporter
			.importConfig(TENANT_ID, pkg, ImportMode.SKIP, false)
			.await().indefinitely();

		// 2. The import is applied and reports the completed type
		assertTrue(report.applied(), report.blockingErrors()::toString);
		assertTrue(
			report.warnings().stream().anyMatch(warning ->
				warning.contains(UNTYPED_ANALYZER_NAME) && warning.contains("standard")),
			"the completed type must be reported: " + report.warnings());

		// 3. The analyzer takes the type of its jsonConfig
		Analyzer analyzer = EntitiesUtils.getEntity(
			UNTYPED_ANALYZER_NAME, analyzerService, sessionFactory);
		assertEquals("standard", analyzer.getType());
		assertTrue(AnalyzerService.declaresType("standard", analyzer.getJsonConfig()));

		// 4. Clean up the analyzer
		EntitiesUtils.removeEntity(UNTYPED_ANALYZER_NAME, analyzerService, sessionFactory);
	}

	@Test
	void create_without_a_required_reference_is_blocked() {
		// A new autocomplete whose fields are not in the package: written, it would
		// break the non-empty constraint on fields, so the plan is rejected before
		// any write, in the preview and in the apply alike.
		Map<String, List<String>> refs = new LinkedHashMap<>();
		refs.put("fields", List.of("DOC_TYPE_FIELD-MISSING"));
		ConfigEntity autocomplete = new ConfigEntity(
			"AUTOCOMPLETE-BLOCKED",
			ConfigEntityType.AUTOCOMPLETE,
			BLOCKED_AUTOCOMPLETE_NAME,
			AutocompleteDTO.builder().name(BLOCKED_AUTOCOMPLETE_NAME).build(),
			refs,
			null);
		ConfigPackage pkg = new ConfigPackage(
			ConfigPackage.CURRENT_SCHEMA_VERSION, null, List.of(autocomplete));

		// 1. The preview names the entity, the reference and the missing target
		ImportReport preview =
			configImporter.importConfig(TENANT_ID, pkg, ImportMode.OVERWRITE, true)
				.await().indefinitely();

		assertEquals(1, preview.blockingErrors().size());
		String error = preview.blockingErrors().getFirst();
		assertTrue(error.contains("AUTOCOMPLETE-BLOCKED"), error);
		assertTrue(error.contains("'fields'"), error);
		assertTrue(error.contains("DOC_TYPE_FIELD-MISSING"), error);

		// 2. The apply is refused with the same error and writes nothing
		ImportReport applied =
			configImporter.importConfig(TENANT_ID, pkg, ImportMode.OVERWRITE, false)
				.await().indefinitely();

		assertFalse(applied.applied());
		assertEquals(preview.blockingErrors(), applied.blockingErrors());
		assertEquals(0, countByName("Autocomplete", BLOCKED_AUTOCOMPLETE_NAME));
	}

	@Test
	void create_without_an_optional_reference_is_applied() {
		// A new suggestion category whose field is not in the package: the field is
		// optional, so the category is created without it and only reported.
		Map<String, List<String>> refs = new LinkedHashMap<>();
		refs.put("docTypeField", List.of("DOC_TYPE_FIELD-MISSING"));
		ConfigEntity category = new ConfigEntity(
			"SUGGESTION_CATEGORY-OPTIONAL",
			ConfigEntityType.SUGGESTION_CATEGORY,
			OPTIONAL_REFERENCE_CATEGORY_NAME,
			SuggestionCategoryDTO.builder()
				.name(OPTIONAL_REFERENCE_CATEGORY_NAME)
				.priority(1f)
				.build(),
			refs,
			null);
		ConfigPackage pkg = new ConfigPackage(
			ConfigPackage.CURRENT_SCHEMA_VERSION, null, List.of(category));

		// 1. The category is created, with the field reported as missing
		ImportReport report =
			configImporter.importConfig(TENANT_ID, pkg, ImportMode.SKIP, false)
				.await().indefinitely();

		assertTrue(report.applied());
		assertTrue(report.blockingErrors().isEmpty());
		assertTrue(
			report.missingReferences().stream().anyMatch(missing ->
				"SUGGESTION_CATEGORY-OPTIONAL".equals(missing.fromRef())
					&& "DOC_TYPE_FIELD-MISSING".equals(missing.targetHandle())),
			"the unresolved field must be reported as missing");
		assertEquals(
			1, countByName("SuggestionCategory", OPTIONAL_REFERENCE_CATEGORY_NAME));

		// 2. Clean up the category
		EntitiesUtils.removeEntity(
			OPTIONAL_REFERENCE_CATEGORY_NAME, suggestionCategoryService,
			sessionFactory);
	}

	@Test
	void a_validation_failure_at_flush_is_reported_as_a_blocking_error() {
		// A new autocomplete on a new text field: the reference resolves, so the
		// plan sees nothing wrong, but a text field cannot serve an autocomplete
		// and validation fails when the entity is written. The whole import is
		// rolled back and the failure reported, instead of an unmapped error.
		Map<String, List<String>> refs = new LinkedHashMap<>();
		refs.put("fields", List.of("DOC_TYPE_FIELD-TEXT"));
		ConfigEntity field = new ConfigEntity(
			"DOC_TYPE_FIELD-TEXT",
			ConfigEntityType.DOC_TYPE_FIELD,
			INVALID_AUTOCOMPLETE_FIELD_NAME,
			DocTypeFieldDTO.builder()
				.name(INVALID_AUTOCOMPLETE_FIELD_NAME)
				.fieldName(INVALID_AUTOCOMPLETE_FIELD_NAME + "-fn")
				.fieldType(FieldType.TEXT)
				.build(),
			new LinkedHashMap<>(),
			null);
		ConfigEntity autocomplete = new ConfigEntity(
			"AUTOCOMPLETE-INVALID",
			ConfigEntityType.AUTOCOMPLETE,
			INVALID_AUTOCOMPLETE_NAME,
			AutocompleteDTO.builder().name(INVALID_AUTOCOMPLETE_NAME).build(),
			refs,
			null);
		// A valid category that depends on the autocomplete, so it is written
		// after it: the violation may surface at its flush, but it is the
		// autocomplete that must be named.
		Map<String, List<String>> categoryRefs = new LinkedHashMap<>();
		categoryRefs.put("docTypeField", List.of("DOC_TYPE_FIELD-TEXT"));
		ConfigEntity category = new ConfigEntity(
			"SUGGESTION_CATEGORY-VALID",
			ConfigEntityType.SUGGESTION_CATEGORY,
			VALID_CATEGORY_NAME,
			SuggestionCategoryDTO.builder()
				.name(VALID_CATEGORY_NAME)
				.priority(1f)
				.build(),
			categoryRefs,
			null);
		ConfigPackage pkg = new ConfigPackage(
			ConfigPackage.CURRENT_SCHEMA_VERSION, null,
			List.of(field, autocomplete, category));

		// 1. The apply is reported as not applied, with the failed property
		ImportReport report =
			configImporter.importConfig(TENANT_ID, pkg, ImportMode.SKIP, false)
				.await().indefinitely();

		assertFalse(report.applied());
		assertTrue(
			report.blockingErrors().stream()
				.anyMatch(error -> error.contains("Autocomplete.fields")),
			() -> "the violation on fields must be reported: "
				+ report.blockingErrors());
		assertTrue(
			report.blockingErrors().stream().anyMatch(error -> error.startsWith(
				"AUTOCOMPLETE-INVALID (" + INVALID_AUTOCOMPLETE_NAME + "): ")),
			() -> "the failed entity must be named: " + report.blockingErrors());
		assertEquals(
			3, report.created(), "the report keeps the plan that was rolled back");

		// 2. Nothing was written, not even the field flushed before the failure
		assertEquals(0, countByName("Autocomplete", INVALID_AUTOCOMPLETE_NAME));
		assertEquals(0, countByName("SuggestionCategory", VALID_CATEGORY_NAME));
		assertEquals(0, countByName("DocTypeField", INVALID_AUTOCOMPLETE_FIELD_NAME));
	}

	@Test
	void a_new_autocomplete_on_existing_fields_is_created() {
		// A copy of an autocomplete whose fields already exist: the fields match
		// and are skipped, so nothing loads them, yet the validator of the new
		// autocomplete reads them when it is written.

		// 1. An autocomplete with two fields
		long sampleTextFieldId = EntitiesUtils.getSampleTextDocTypeFieldId(
			docTypeFieldService, sessionFactory);
		Long fieldOneId = EntitiesUtils.createSubField(
			sampleTextFieldId,
			searchAsYouTypeField(COPIED_FIELD_ONE_NAME, "sample.copiedone"),
			docTypeFieldService).getId();
		Long fieldTwoId = EntitiesUtils.createSubField(
			sampleTextFieldId,
			searchAsYouTypeField(COPIED_FIELD_TWO_NAME, "sample.copiedtwo"),
			docTypeFieldService).getId();
		EntitiesUtils.createEntity(
			AutocompleteDTO.builder()
				.name(COPIED_AUTOCOMPLETE_NAME)
				.fieldIds(Set.of(fieldOneId, fieldTwoId))
				.build(),
			autocompleteService, sessionFactory);

		// 2. A deep export of the autocompletes, with ours renamed into a copy
		ConfigPackage pkg = configExporter
			.export(TENANT_ID, List.of(ConfigEntityType.AUTOCOMPLETE), true)
			.await().indefinitely();
		List<ConfigEntity> entities = new ArrayList<>(pkg.getEntities());
		entities.replaceAll(entity ->
			entity.getType() == ConfigEntityType.AUTOCOMPLETE
				&& COPIED_AUTOCOMPLETE_NAME.equals(entity.getKey())
				? new ConfigEntity(
					entity.getRef(), entity.getType(), AUTOCOMPLETE_COPY_NAME,
					((AutocompleteDTO) entity.getAttributes()).toBuilder()
						.name(AUTOCOMPLETE_COPY_NAME)
						.build(),
					entity.getReferences(), entity.getRedactedFields())
				: entity);
		ConfigPackage copy = new ConfigPackage(pkg.getSchemaVersion(), null, entities);

		// 3. SKIP creates the copy on the same fields
		ImportReport report =
			configImporter.importConfig(TENANT_ID, copy, ImportMode.SKIP, false)
				.await().indefinitely();

		assertTrue(report.applied());
		Autocomplete created = EntitiesUtils.getAutocomplete(
			AUTOCOMPLETE_COPY_NAME, autocompleteService, sessionFactory);
		assertEquals(Set.of(fieldOneId, fieldTwoId), idsOf(created.getFields()));

		// 4. Clean up both autocompletes, then their fields
		EntitiesUtils.removeEntity(
			AUTOCOMPLETE_COPY_NAME, autocompleteService, sessionFactory);
		EntitiesUtils.removeEntity(
			COPIED_AUTOCOMPLETE_NAME, autocompleteService, sessionFactory);
		EntitiesUtils.removeEntity(fieldOneId, docTypeFieldService, sessionFactory);
		EntitiesUtils.removeEntity(fieldTwoId, docTypeFieldService, sessionFactory);
	}

	@Test
	void overwrite_keeps_the_index_configuration_the_package_does_not_write() {
		// 1. A datasource whose first index asks for a chunk window
		createDatasource(INDEX_DATASOURCE_NAME, 3, "{\"batch\": 8}");

		try {
			// 2. A package that does not write the index configuration, as one
			// exported before it existed does not
			ConfigPackage pkg = configExporter.export(TENANT_ID).await().indefinitely();
			ConfigEntity entity = datasourceEntity(pkg, INDEX_DATASOURCE_NAME);
			entity.setAttributes(DatasourceDTO.builder()
				.name(INDEX_DATASOURCE_NAME)
				.build());
			entity.setAttributeKeys(Set.of("name"));

			ImportReport report = configImporter
				.importConfig(TENANT_ID, pkg, ImportMode.OVERWRITE, false)
				.await().indefinitely();

			// 3. The datasource keeps what it had
			assertTrue(report.applied());

			Datasource datasource = loadDatasource(INDEX_DATASOURCE_NAME);
			assertEquals(3, datasource.getChunkWindowSize());
			assertEquals("{\"batch\": 8}", datasource.getEmbeddingJsonConfig());
		}
		finally {
			removeDatasource(INDEX_DATASOURCE_NAME);
		}
	}

	@Test
	void overwrite_resets_the_index_configuration_the_package_writes_as_null() {
		// 1. A datasource whose first index asks for a chunk window
		createDatasource(INDEX_DATASOURCE_NAME, 3, "{\"batch\": 8}");

		try {
			// 2. A package that writes those keys as null
			ConfigPackage pkg = configExporter.export(TENANT_ID).await().indefinitely();
			ConfigEntity entity = datasourceEntity(pkg, INDEX_DATASOURCE_NAME);
			entity.setAttributes(DatasourceDTO.builder()
				.name(INDEX_DATASOURCE_NAME)
				.build());
			entity.setAttributeKeys(Set.of(
				"name", "chunkWindowSize", "embeddingJsonConfig"));

			configImporter.importConfig(TENANT_ID, pkg, ImportMode.OVERWRITE, false)
				.await().indefinitely();

			// 3. The datasource goes back to the defaults
			Datasource datasource = loadDatasource(INDEX_DATASOURCE_NAME);
			assertEquals(0, datasource.getChunkWindowSize());
			assertEquals("{}", datasource.getEmbeddingJsonConfig());
		}
		finally {
			removeDatasource(INDEX_DATASOURCE_NAME);
		}
	}

	@Test
	void overwrite_keeps_the_secret_of_the_embedding_configuration() {
		// 1. A datasource whose first index embeds with a model that needs a secret
		createDatasource(
			INDEX_DATASOURCE_NAME, 3, "{\"url\":\"https://x\",\"password\":\"secret\"}");

		try {
			// 2. The export redacts the secret
			ConfigPackage pkg = configExporter.export(TENANT_ID).await().indefinitely();
			ConfigEntity entity = datasourceEntity(pkg, INDEX_DATASOURCE_NAME);

			assertTrue(
				entity.getRedactedFields().contains("embeddingJsonConfig.password"),
				"the secret must be redacted: " + entity.getRedactedFields());
			assertFalse(
				((DatasourceDTO) entity.getAttributes()).getEmbeddingJsonConfig()
					.contains("secret"));

			// 3. Importing it back overwrites the datasource without losing it
			configImporter.importConfig(TENANT_ID, pkg, ImportMode.OVERWRITE, false)
				.await().indefinitely();

			assertTrue(
				loadDatasource(INDEX_DATASOURCE_NAME).getEmbeddingJsonConfig()
					.contains("secret"));
		}
		finally {
			removeDatasource(INDEX_DATASOURCE_NAME);
		}
	}

	@Test
	void create_never_persists_the_secret_of_the_embedding_configuration() {
		// 1. A new datasource whose embedding secret arrives already redacted
		ConfigEntity entity = new ConfigEntity(
			"DATASOURCE-NEW",
			ConfigEntityType.DATASOURCE,
			NEW_DATASOURCE_NAME,
			DatasourceDTO.builder()
				.name(NEW_DATASOURCE_NAME)
				.embeddingJsonConfig(
					"{\"url\":\"https://x\",\"password\":\""
						+ ConfigRedactor.PLACEHOLDER + "\"}")
				.build(),
			new LinkedHashMap<>(),
			List.of("embeddingJsonConfig.password"));
		entity.setAttributeKeys(Set.of("name", "embeddingJsonConfig"));

		try {
			// 2. There is no target to restore it from
			ImportReport report = configImporter
				.importConfig(
					TENANT_ID,
					new ConfigPackage(
						ConfigPackage.CURRENT_SCHEMA_VERSION, null, List.of(entity)),
					ImportMode.SKIP, false)
				.await().indefinitely();

			assertTrue(report.applied(), "blocking: " + report.blockingErrors());

			// 3. The datasource keeps the rest of the configuration, and neither
			// the placeholder nor a secret is stored
			String config = loadDatasource(NEW_DATASOURCE_NAME).getEmbeddingJsonConfig();
			assertTrue(config.contains("https://x"), config);
			assertFalse(config.contains(ConfigRedactor.PLACEHOLDER), config);
		}
		finally {
			removeDatasource(NEW_DATASOURCE_NAME);
		}
	}

	@Test
	void a_knn_datasource_without_a_field_to_embed_blocks_the_import() {
		// a datasource that asks for a knn index but says nothing of the field
		ConfigPackage pkg = packageWithNewDatasource(
			DatasourceDTO.builder()
				.name(NEW_DATASOURCE_NAME)
				.knnIndex(true)
				.build(),
			Set.of("name", "knnIndex"),
			Map.of());

		for (boolean dryRun : List.of(true, false)) {
			ImportReport report = configImporter
				.importConfig(TENANT_ID, pkg, ImportMode.SKIP, dryRun)
				.await().indefinitely();

			// the reason names the datasource and nothing is written
			assertTrue(
				report.blockingErrors().stream().anyMatch(error ->
					error.contains(NEW_DATASOURCE_NAME)
						&& error.contains("embeddingDocTypeField")),
				"the missing field must be reported: " + report.blockingErrors());
			assertFalse(report.applied());
			assertEquals(0, countByName("Datasource", NEW_DATASOURCE_NAME));
		}
	}

	@Test
	void a_knn_datasource_without_an_embedding_model_blocks_the_import() {
		// 1. A tenant that has no embedding model enabled
		Long modelId = setTenantEmbeddingModel(null);

		try {
			// 2. A package that asks for a knn index and brings no model
			ConfigPackage pkg = packageWithNewDatasource(
				DatasourceDTO.builder()
					.name(NEW_DATASOURCE_NAME)
					.knnIndex(true)
					.build(),
				Set.of("name", "knnIndex"),
				Map.of("embeddingDocTypeField", List.of("DOC_TYPE_FIELD-ANY")));

			ImportReport report = configImporter
				.importConfig(TENANT_ID, pkg, ImportMode.SKIP, true)
				.await().indefinitely();

			// 3. The import is refused, naming the datasource
			assertTrue(
				report.blockingErrors().stream().anyMatch(error ->
					error.contains(NEW_DATASOURCE_NAME)
						&& error.contains("embedding model")),
				"the missing model must be reported: " + report.blockingErrors());
		}
		finally {
			setTenantEmbeddingModel(modelId);
		}
	}

	@Test
	void a_datasource_without_a_knn_index_does_not_block_the_import() {
		ConfigPackage pkg = packageWithNewDatasource(
			DatasourceDTO.builder()
				.name(NEW_DATASOURCE_NAME)
				.knnIndex(false)
				.build(),
			Set.of("name", "knnIndex"),
			Map.of());

		ImportReport report = configImporter
			.importConfig(TENANT_ID, pkg, ImportMode.SKIP, true)
			.await().indefinitely();

		assertTrue(report.blockingErrors().isEmpty());
		assertTrue(report.warnings().isEmpty());
	}

	@Test
	void a_datasource_from_a_package_without_index_configuration_is_reported() {
		// a package exported before the index configuration existed
		ConfigPackage pkg = packageWithNewDatasource(
			DatasourceDTO.builder().name(NEW_DATASOURCE_NAME).build(),
			Set.of("name"),
			Map.of());

		ImportReport report = configImporter
			.importConfig(TENANT_ID, pkg, ImportMode.SKIP, true)
			.await().indefinitely();

		assertTrue(
			report.warnings().stream().anyMatch(warning ->
				warning.contains(NEW_DATASOURCE_NAME)
					&& warning.contains("no index configuration")),
			"the missing configuration must be reported: " + report.warnings());
		assertTrue(report.blockingErrors().isEmpty());
	}

	@Test
	void overwrite_reports_an_index_configuration_that_differs_from_the_data_index() {
		// 1. A datasource that already has a dataIndex, which is not a knn index
		createDatasource(INDEX_DATASOURCE_NAME, 3, "{}");

		try {
			// 2. A package that asks for another chunk window
			ConfigPackage pkg = configExporter.export(TENANT_ID).await().indefinitely();
			ConfigEntity entity = datasourceEntity(pkg, INDEX_DATASOURCE_NAME);
			DatasourceDTO dto = (DatasourceDTO) entity.getAttributes();
			dto.setChunkWindowSize(7);

			ImportReport report = configImporter
				.importConfig(TENANT_ID, pkg, ImportMode.OVERWRITE, true)
				.await().indefinitely();

			// 3. The report says the dataIndex it has is kept
			assertTrue(
				report.warnings().stream().anyMatch(warning ->
					warning.contains(INDEX_DATASOURCE_NAME)
						&& warning.contains("chunkWindowSize")),
				"the difference must be reported: " + report.warnings());
			assertTrue(report.blockingErrors().isEmpty());
		}
		finally {
			removeDatasource(INDEX_DATASOURCE_NAME);
		}
	}

	private ConfigPackage packageWithNewDatasource(
		DatasourceDTO attributes, Set<String> attributeKeys,
		Map<String, List<String>> references) {

		ConfigEntity entity = new ConfigEntity(
			"DATASOURCE-NEW",
			ConfigEntityType.DATASOURCE,
			NEW_DATASOURCE_NAME,
			attributes,
			new LinkedHashMap<>(references),
			null);
		entity.setAttributeKeys(attributeKeys);

		return new ConfigPackage(
			ConfigPackage.CURRENT_SCHEMA_VERSION, null, List.of(entity));
	}

	private static ConfigEntity datasourceEntity(ConfigPackage pkg, String name) {
		return pkg.getEntities().stream()
			.filter(entity -> entity.getType() == ConfigEntityType.DATASOURCE)
			.filter(entity -> name.equals(entity.getKey()))
			.findFirst()
			.orElseThrow();
	}

	private void createDatasource(
		String name, int chunkWindowSize, String embeddingJsonConfig) {

		var pluginDriver = pluginDriverService
			.findByName(TENANT_ID, Initializer.INIT_DATASOURCE_PLUGIN)
			.await().indefinitely();

		datasourceService.createDatasourceConnection(
			DatasourceConnectionObjects.DATASOURCE_CONNECTION_DTO_BUILDER()
				.name(name)
				.pluginDriverId(pluginDriver.getId())
				.chunkWindowSize(chunkWindowSize)
				.embeddingJsonConfig(embeddingJsonConfig)
				.dataIndex(DataIndexDTO.builder()
					.name(name + " - dataIndex")
					.build())
				.build()
		).await().indefinitely();
	}

	private Datasource loadDatasource(String name) {
		return sessionFactory.withTransaction(TENANT_ID, (s, t) -> s
			.createQuery("select d from Datasource d where d.name = :name", Datasource.class)
			.setParameter("name", name)
			.getSingleResult()
		).await().indefinitely();
	}

	private void removeDatasource(String name) {
		datasourceService.findByName(TENANT_ID, name)
			.flatMap(datasource -> datasourceService.deleteById(datasource.getId()))
			.await().indefinitely();
	}

	/**
	 * Binds the tenant to the given embedding model, or to none when it is null,
	 * and returns the id of the one it was bound to.
	 */
	private Long setTenantEmbeddingModel(Long embeddingModelId) {
		return sessionFactory.withTransaction(TENANT_ID, (s, t) ->
			s.find(TenantBinding.class, 1L).flatMap(binding -> {
				Long previous = binding.getEmbeddingModel() == null
					? null
					: binding.getEmbeddingModel().getId();
				binding.setEmbeddingModel(embeddingModelId == null
					? null
					: s.getReference(EmbeddingModel.class, embeddingModelId));

				return s.persist(binding).call(s::flush).replaceWith(previous);
			})
		).await().indefinitely();
	}

	private Long seedCharFilter(String name, String jsonConfig) {
		return sessionFactory.withTransaction(TENANT_ID, (s, t) -> {
			CharFilter charFilter = new CharFilter();
			charFilter.setName(name);
			charFilter.setJsonConfig(jsonConfig);
			return s.persist(charFilter).call(s::flush).replaceWith(charFilter);
		}).await().indefinitely().getId();
	}

	private String loadCharFilterJsonConfig(Long id) {
		return sessionFactory.withTransaction(TENANT_ID, (s, t) ->
			s.find(CharFilter.class, id).map(CharFilter::getJsonConfig)
		).await().indefinitely();
	}

	private long count(String query) {
		return sessionFactory.withTransaction(TENANT_ID, (s, t) ->
			s.createQuery(query, Long.class).getSingleResult()
		).await().indefinitely();
	}

	private long countByName(String jpqlEntity, String name) {
		return sessionFactory.withTransaction(TENANT_ID, (s, t) ->
			s.createQuery(
					"select count(e) from " + jpqlEntity + " e where e.name = :name",
					Long.class)
				.setParameter("name", name)
				.getSingleResult()
		).await().indefinitely();
	}

	/**
	 * Imports the package as a dry-run, then applies it, and asserts that the
	 * preview announced exactly what the apply did: the same actions and counts,
	 * with every package entity accounted for. Returns the apply report.
	 */
	private ImportReport previewThenApply(ConfigPackage pkg, ImportMode mode) {
		ImportReport preview =
			configImporter.importConfig(TENANT_ID, pkg, mode, true)
				.await().indefinitely();
		ImportReport applied =
			configImporter.importConfig(TENANT_ID, pkg, mode, false)
				.await().indefinitely();

		assertEquals(preview.actions(), applied.actions(),
			"the preview must plan the actions the apply takes");
		assertEquals(preview.created(), applied.created());
		assertEquals(preview.overwritten(), applied.overwritten());
		assertEquals(preview.skipped(), applied.skipped());
		assertEquals(pkg.getEntities().size(), applied.actions().size(),
			"every package entity, join entities included, must be planned");
		assertEquals(
			pkg.getEntities().size(),
			applied.created() + applied.overwritten() + applied.skipped());
		return applied;
	}

	private static PlannedAction.Action actionOf(ImportReport report, String ref) {
		return report.actions().stream()
			.filter(action -> ref.equals(action.ref()))
			.map(PlannedAction::action)
			.findFirst()
			.orElseThrow(() -> new AssertionError("no action planned for " + ref));
	}

	/**
	 * Seeds a new pipeline joined to an existing enrich item, and an ACL mapping
	 * between an existing plugin driver and an existing doc type field.
	 */
	private SeededJoins seedJoins(
		String pipelineName, float weight, UserField userField) {

		Long enrichItemId = firstId("EnrichItem");
		Long pluginDriverId = firstId("PluginDriver");
		Long docTypeFieldId = firstId("DocTypeField");

		Long pipelineId = sessionFactory.withTransaction(TENANT_ID, (s, t) -> {
			EnrichPipeline pipeline = new EnrichPipeline();
			pipeline.setName(pipelineName);
			return s.persist(pipeline).call(s::flush).replaceWith(pipeline);
		}).await().indefinitely().getId();

		sessionFactory.withTransaction(TENANT_ID, (s, t) -> {
			EnrichPipelineItem item = new EnrichPipelineItem();
			item.setKey(EnrichPipelineItemKey.of(pipelineId, enrichItemId));
			item.setEnrichPipeline(s.getReference(EnrichPipeline.class, pipelineId));
			item.setEnrichItem(s.getReference(EnrichItem.class, enrichItemId));
			item.setWeight(weight);

			AclMapping mapping = new AclMapping();
			mapping.setKey(
				PluginDriverDocTypeFieldKey.of(pluginDriverId, docTypeFieldId));
			mapping.setPluginDriver(
				s.getReference(PluginDriver.class, pluginDriverId));
			mapping.setDocTypeField(
				s.getReference(DocTypeField.class, docTypeFieldId));
			mapping.setUserField(userField);

			return s.persistAll(item, mapping);
		}).await().indefinitely();

		return new SeededJoins(
			pipelineId, enrichItemId, pluginDriverId, docTypeFieldId);
	}

	/**
	 * The package with the two seeded joins carrying the given values instead of
	 * the exported ones.
	 */
	private static ConfigPackage withJoinValues(
		ConfigPackage pkg, SeededJoins joins, float weight, UserField userField) {

		List<ConfigEntity> entities = new ArrayList<>(pkg.getEntities());
		entities.replaceAll(entity -> {
			if (joins.enrichPipelineItemRef().equals(entity.getRef())) {
				return new ConfigEntity(
					entity.getRef(), entity.getType(), entity.getKey(),
					new EnrichPipelineItemRepresentation(weight),
					entity.getReferences(), entity.getRedactedFields());
			}
			if (joins.aclMappingRef().equals(entity.getRef())) {
				return new ConfigEntity(
					entity.getRef(), entity.getType(), entity.getKey(),
					new AclMappingRepresentation(userField),
					entity.getReferences(), entity.getRedactedFields());
			}
			return entity;
		});
		return new ConfigPackage(pkg.getSchemaVersion(), pkg.getMetadata(), entities);
	}

	private Long boundEmbeddingModelId() {
		return sessionFactory.withTransaction(TENANT_ID, (s, t) ->
			s.createQuery(
					"select tb.embeddingModel.id from TenantBinding tb "
						+ "where tb.id = 1",
					Long.class)
				.getSingleResultOrNull()
		).await().indefinitely();
	}

	private Long embeddingModelId(String name) {
		return EntitiesUtils.getEntity(name, embeddingModelService, sessionFactory)
			.getId();
	}

	private void createEmbeddingModel(String name) {
		EntitiesUtils.createEntity(
			EmbeddingModelDTO.builder().name(name).vectorSize(1536).build(),
			embeddingModelService, sessionFactory);
	}

	private void restoreEmbeddingModelBinding(Long embeddingModelId) {
		if (embeddingModelId != null) {
			embeddingModelService.enable(embeddingModelId).await().indefinitely();
			return;
		}
		sessionFactory.withTransaction(TENANT_ID, (s, t) ->
			s.createMutationQuery(
					"update TenantBinding tb set tb.embeddingModel = null "
						+ "where tb.id = 1")
				.executeUpdate()
		).await().indefinitely();
	}

	private static ConfigPackage withEnabledEmbeddingModel(
		ConfigPackage pkg, String embeddingModelName) {

		String ref = pkg.getEntities().stream()
			.filter(entity -> entity.getType() == ConfigEntityType.EMBEDDING_MODEL
				&& embeddingModelName.equals(entity.getKey()))
			.map(ConfigEntity::getRef)
			.findFirst()
			.orElseThrow();
		ConfigMetadata source = pkg.getMetadata();
		ConfigMetadata metadata = new ConfigMetadata(
			source.getExportedAt(), source.getSourceVirtualHost(),
			source.getActiveBucketRef(), ref,
			source.getEnabledLargeLanguageModelRef());

		return new ConfigPackage(
			pkg.getSchemaVersion(), metadata, pkg.getEntities());
	}

	private Long firstId(String jpqlEntity) {
		return sessionFactory.withTransaction(TENANT_ID, (s, t) ->
			s.createQuery("select min(e.id) from " + jpqlEntity + " e", Long.class)
				.getSingleResult()
		).await().indefinitely();
	}

	private Float loadWeight(Long pipelineId, Long enrichItemId) {
		EnrichPipelineItemKey key = EnrichPipelineItemKey.of(pipelineId, enrichItemId);
		return sessionFactory.withTransaction(TENANT_ID, (s, t) ->
			s.find(EnrichPipelineItem.class, key)
				.onItem().ifNotNull().transform(EnrichPipelineItem::getWeight)
		).await().indefinitely();
	}

	private UserField loadUserField(Long pluginDriverId, Long docTypeFieldId) {
		PluginDriverDocTypeFieldKey key =
			PluginDriverDocTypeFieldKey.of(pluginDriverId, docTypeFieldId);
		return sessionFactory.withTransaction(TENANT_ID, (s, t) ->
			s.find(AclMapping.class, key)
				.onItem().ifNotNull().transform(AclMapping::getUserField)
		).await().indefinitely();
	}

	private void removeJoinRows(SeededJoins joins) {
		removeEnrichPipelineItem(joins.pipelineId(), joins.enrichItemId());

		PluginDriverDocTypeFieldKey key = PluginDriverDocTypeFieldKey.of(
			joins.pluginDriverId(), joins.docTypeFieldId());
		sessionFactory.withTransaction(TENANT_ID, (s, t) ->
			s.find(AclMapping.class, key)
				.onItem().ifNotNull().call(mapping -> s.remove(mapping))
		).await().indefinitely();
	}

	private void removeEnrichPipelineItem(Long pipelineId, Long enrichItemId) {
		EnrichPipelineItemKey key = EnrichPipelineItemKey.of(pipelineId, enrichItemId);
		sessionFactory.withTransaction(TENANT_ID, (s, t) ->
			s.find(EnrichPipelineItem.class, key)
				.onItem().ifNotNull().call(item -> s.remove(item))
		).await().indefinitely();
	}

	private List<Long> firstIds(String jpqlEntity, int count) {
		List<Long> ids = sessionFactory.withTransaction(TENANT_ID, (s, t) ->
			s.createQuery(
					"select e.id from " + jpqlEntity + " e order by e.id", Long.class)
				.setMaxResults(count)
				.getResultList()
		).await().indefinitely();
		if (ids.size() < count) {
			throw new IllegalStateException(
				"the test tenant must have " + count + " " + jpqlEntity + " rows");
		}
		return ids;
	}

	private Set<Long> bucketLanguageIds(Long bucketId) {
		return Set.copyOf(sessionFactory.withTransaction(TENANT_ID, (s, t) ->
			s.createQuery(
					"select l.id from Bucket b join b.availableLanguages l "
						+ "where b.id = :id",
					Long.class)
				.setParameter("id", bucketId)
				.getResultList()
		).await().indefinitely());
	}

	private Set<String> bucketTabNames(Long bucketId) {
		return Set.copyOf(sessionFactory.withTransaction(TENANT_ID, (s, t) ->
			s.createQuery(
					"select tab.name from Bucket b join b.tabs tab where b.id = :id",
					String.class)
				.setParameter("id", bucketId)
				.getResultList()
		).await().indefinitely());
	}

	private Long seedBucketWithTabs(String bucketName) {
		EntitiesUtils.createBucket(bucketName, bucketService, sessionFactory);
		Long bucketId = EntitiesUtils.getEntity(
			bucketName, bucketService, sessionFactory).getId();
		for (int index = 1; index <= 2; index++) {
			String name = tabName(bucketName, index);
			EntitiesUtils.createEntity(
				TabDTO.builder().name(name).priority(index).build(),
				tabService, sessionFactory);
			Long tabId = EntitiesUtils.getEntity(
				name, tabService, sessionFactory).getId();
			bucketService.addTabToBucket(bucketId, tabId).await().indefinitely();
		}
		return bucketId;
	}

	private void removeBucket(String name) {
		Bucket bucket = EntitiesUtils.getEntity(name, bucketService, sessionFactory);
		EntitiesUtils.cleanBucket(bucket, bucketService);
		EntitiesUtils.removeEntity(name, bucketService, sessionFactory);
	}

	private void removeBucketWithTabs(String bucketName) {
		removeBucket(bucketName);
		for (int index = 1; index <= 2; index++) {
			EntitiesUtils.removeEntity(
				tabName(bucketName, index), tabService, sessionFactory);
		}
	}

	private static ConfigEntity bucketNode(
		String ref, String name, Map<String, List<String>> references) {

		return new ConfigEntity(
			ref, ConfigEntityType.BUCKET, name,
			BucketDTO.builder().name(name).build(),
			references, null);
	}

	private static Set<Long> idsOf(Set<DocTypeField> fields) {
		return fields.stream().map(DocTypeField::getId).collect(Collectors.toSet());
	}

	private static DocTypeFieldDTO searchAsYouTypeField(String name, String fieldName) {
		return DocTypeFieldDTO.builder()
			.name(name)
			.fieldName(fieldName)
			.fieldType(FieldType.SEARCH_AS_YOU_TYPE)
			.build();
	}

	private static String tabName(String bucketName, int index) {
		return bucketName + " tab-" + index;
	}

	private static ConfigEntity analyzerNode(
		String ref, String name, String type, Map<String, List<String>> references) {

		return analyzerNode(
			ref, name, type, "{\"type\":\"" + type + "\"}", references);
	}

	private static ConfigEntity analyzerNode(
		String ref, String name, String type, String jsonConfig,
		Map<String, List<String>> references) {

		return new ConfigEntity(
			ref, ConfigEntityType.ANALYZER, name,
			AnalyzerDTO.builder()
				.name(name)
				.type(type)
				.jsonConfig(jsonConfig)
				.build(),
			references, null);
	}

	private Analyzer loadAnalyzerWithParts(Long analyzerId) {
		return sessionFactory.withTransaction(TENANT_ID, (s, t) ->
			s.find(Analyzer.class, analyzerId)
				.call(analyzer -> s.fetch(analyzer.getCharFilters()))
				.call(analyzer -> s.fetch(analyzer.getTokenFilters()))
		).await().indefinitely();
	}

	private void removeAnalyzerWithParts(String analyzerName) {
		EntitiesUtils.removeEntity(analyzerName, analyzerService, sessionFactory);
		EntitiesUtils.removeEntity(
			analyzerName + " char filter", charFilterService, sessionFactory);
		EntitiesUtils.removeEntity(
			analyzerName + " token filter", tokenFilterService, sessionFactory);
		EntitiesUtils.removeEntity(
			analyzerName + " tokenizer", tokenizerService, sessionFactory);
	}

	private Long seedCustomAnalyzerWithParts(String analyzerName) {
		Long charFilterId = charFilterService.create(CharFilterDTO.builder()
			.name(analyzerName + " char filter")
			.type("html_strip")
			.build()
		).await().indefinitely().getId();
		Long tokenFilterId = tokenFilterService.create(TokenFilterDTO.builder()
			.name(analyzerName + " token filter")
			.type("lowercase")
			.build()
		).await().indefinitely().getId();
		Long tokenizerId = tokenizerService.create(TokenizerDTO.builder()
			.name(analyzerName + " tokenizer")
			.type("whitespace")
			.build()
		).await().indefinitely().getId();

		return analyzerService.create(AnalyzerWithListsDTO.builder()
			.name(analyzerName)
			.type("custom")
			.jsonConfig("{\"type\":\"custom\"}")
			.charFilterIds(Set.of(charFilterId))
			.tokenFilterIds(Set.of(tokenFilterId))
			.tokenizerId(tokenizerId)
			.build()
		).await().indefinitely().getId();
	}

	private static ConfigEntity tabNode(String ref, String name) {
		return new ConfigEntity(
			ref, ConfigEntityType.TAB, name,
			TabDTO.builder().name(name).priority(1).build(),
			new LinkedHashMap<>(), null);
	}

	/**
	 * The endpoints of the two join rows seeded by a test: a pipeline-to-item join
	 * and a plugin-driver-to-field ACL mapping, with their package handles.
	 */
	private record SeededJoins(
		Long pipelineId, Long enrichItemId, Long pluginDriverId,
		Long docTypeFieldId) {

		String enrichPipelineItemRef() {
			return ConfigEntityType.ENRICH_PIPELINE_ITEM.name()
				+ "-" + pipelineId + "-" + enrichItemId;
		}

		String aclMappingRef() {
			return ConfigEntityType.ACL_MAPPING.name()
				+ "-" + pluginDriverId + "-" + docTypeFieldId;
		}

	}

}
