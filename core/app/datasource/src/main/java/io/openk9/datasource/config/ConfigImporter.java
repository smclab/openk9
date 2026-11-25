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

import java.lang.reflect.Field;
import java.lang.reflect.Method;
import java.lang.reflect.ParameterizedType;
import java.lang.reflect.Type;
import java.util.ArrayList;
import java.util.Collection;
import java.util.HashMap;
import java.util.HashSet;
import java.util.IdentityHashMap;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Map;
import java.util.Optional;
import java.util.Set;
import java.util.concurrent.ConcurrentHashMap;
import java.util.function.Predicate;

import jakarta.enterprise.context.ApplicationScoped;
import jakarta.inject.Inject;
import jakarta.persistence.ManyToMany;
import jakarta.persistence.ManyToOne;
import jakarta.persistence.OneToMany;
import jakarta.persistence.OneToOne;
import jakarta.validation.ConstraintViolation;
import jakarta.validation.ConstraintViolationException;
import jakarta.validation.constraints.NotEmpty;
import jakarta.validation.constraints.NotNull;

import io.openk9.datasource.config.model.ConfigEntity;
import io.openk9.datasource.config.model.ConfigMetadata;
import io.openk9.datasource.config.model.ConfigPackage;
import io.openk9.datasource.config.model.ImportMode;
import io.openk9.datasource.config.model.ImportPlan;
import io.openk9.datasource.config.model.ImportReport;
import io.openk9.datasource.config.model.ImportReport.MissingReference;
import io.openk9.datasource.config.model.ImportReport.SecretToReenter;
import io.openk9.datasource.config.model.PlannedAction;
import io.openk9.datasource.config.model.representation.AclMappingRepresentation;
import io.openk9.datasource.config.model.representation.EnrichPipelineItemRepresentation;
import io.openk9.datasource.model.AclMapping;
import io.openk9.datasource.model.Analyzer;
import io.openk9.datasource.model.Analyzer_;
import io.openk9.datasource.model.Bucket;
import io.openk9.datasource.model.DocTypeField;
import io.openk9.datasource.model.EmbeddingModel;
import io.openk9.datasource.model.EnrichItem;
import io.openk9.datasource.model.EnrichPipeline;
import io.openk9.datasource.model.EnrichPipelineItem;
import io.openk9.datasource.model.EnrichPipelineItemKey;
import io.openk9.datasource.model.LargeLanguageModel;
import io.openk9.datasource.model.PluginDriver;
import io.openk9.datasource.model.PluginDriverDocTypeFieldKey;
import io.openk9.datasource.model.TenantBinding;
import io.openk9.datasource.model.dto.base.AnalyzerDTO;
import io.openk9.datasource.model.util.K9Entity;
import io.openk9.datasource.service.AnalyzerService;
import io.openk9.datasource.service.exception.InvalidAnalyzerConfigurationException;

import com.fasterxml.jackson.core.JsonProcessingException;
import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.databind.node.ArrayNode;
import com.fasterxml.jackson.databind.node.ObjectNode;
import io.smallrye.mutiny.Uni;
import org.hibernate.reactive.mutiny.Mutiny;
import org.jboss.logging.Logger;

/**
 * Imports a {@link ConfigPackage} into a target tenant, either previewing the
 * plan (dry-run) or applying it in a single transaction.
 * <p>
 * The plan (from {@link ConfigMatcher}) is matched and applied on the same
 * session, so nothing changes between planning and writing. Regular entities are
 * created or overwritten generically: scalars come from the typed attributes DTO
 * through {@link ConfigEntityMapper}, whose {@code entity}/{@code update} overload is
 * selected by entity type and maps the DTO its own signature declares (so a
 * create-only field such as {@code RAGConfiguration.type} is mapped on create), and
 * every association is (re)wired from the package {@code references} to the real
 * target ids resolved along the way. The two composite-key join entities ({@code EnrichPipelineItem},
 * {@code AclMapping}) are written from their resolved endpoints, as their planned
 * action says. Finally the tenant's {@code TenantBinding} is rebound to the imported
 * bucket and models.
 * <p>
 * Secrets are never clobbered: the exporter replaces them with a placeholder and
 * records their paths, so on overwrite the target's current value is restored into
 * the incoming DTO, and on create the redacted paths are left unset (emptied
 * inside {@code jsonConfig}, whose keys are kept).
 */
@ApplicationScoped
public class ConfigImporter {

	private static final Logger log = Logger.getLogger(ConfigImporter.class);

	private static final List<String> ANALYZER_PARTS =
		List.of(Analyzer_.TOKENIZER, Analyzer_.CHAR_FILTERS, Analyzer_.TOKEN_FILTERS);

	private final Mutiny.SessionFactory sessionFactory;
	private final ConfigMatcher matcher;
	private final AnalyzerService analyzerService;
	private final ConfigEntityMapper configEntityMapper;
	private final ObjectMapper objectMapper;

	// Caches of the reflectively-resolved ConfigEntityMapper import methods,
	// keyed by entity type.
	private static final List<String> JSON_FIELDS =
		List.of("jsonConfig", "embeddingJsonConfig");

	private final Map<Class<?>, Method> entityMethods = new ConcurrentHashMap<>();
	private final Map<Class<?>, Method> updateMethods = new ConcurrentHashMap<>();

	@Inject
	public ConfigImporter(
		Mutiny.SessionFactory sessionFactory,
		ConfigMatcher matcher,
		ConfigEntityMapper configEntityMapper,
		ObjectMapper objectMapper,
		AnalyzerService analyzerService) {

		this.sessionFactory = sessionFactory;
		this.matcher = matcher;
		this.analyzerService = analyzerService;
		this.configEntityMapper = configEntityMapper;
		this.objectMapper = objectMapper;
	}

	/**
	 * Matches the package against the tenant and, unless {@code dryRun}, applies
	 * the resulting plan in a single transaction. The report is always fully
	 * populated (actions, counts, missing references, secrets to re-enter); on a
	 * dry-run nothing is written and {@code applied} is {@code false}, on apply the
	 * writes are committed and {@code resolvedIds} is returned. A cyclic package,
	 * one whose natural keys are ambiguous, or a plan that would create an entity
	 * without a target for a required association is rejected cleanly into
	 * {@code blockingErrors} without writing anything. An apply that fails
	 * validation when an entity is written is rolled back and reported the same
	 * way.
	 *
	 * @param tenantId the target schema/tenant
	 * @param pkg      the configuration package to import
	 * @param mode     what to do with entities that already exist
	 * @param dryRun   {@code true} previews the plan, {@code false} applies it
	 * @return the import report
	 */
	public Uni<ImportReport> importConfig(
		String tenantId, ConfigPackage pkg, ImportMode mode, boolean dryRun) {

		List<MissingReference> missingReferences = missingReferences(pkg);

		return sessionFactory.withTransaction(tenantId, (s, t) ->
				matcher.plan(s, pkg, mode).flatMap(plan ->
					IndexIntentChecker.check(s, pkg, plan).flatMap(findings -> {
						List<SecretToReenter> secrets = secretsToReenter(pkg, plan);
						CompletedPackage completed = completeAnalyzerTypes(pkg, plan);
						List<String> blockingErrors =
							new ArrayList<>(blockingErrors(pkg, plan));
						blockingErrors.addAll(analyzerTypeErrors(completed.pkg(), plan));
						blockingErrors.addAll(findings.errors());
						List<String> warnings = new ArrayList<>(findings.warnings());
						warnings.addAll(completed.warnings());
						warnings.addAll(droppedAnalyzerParts(completed.pkg(), plan));
						if (dryRun || !blockingErrors.isEmpty()) {
							return Uni.createFrom().item(report(
								dryRun, false, mode, plan, missingReferences, secrets,
								blockingErrors, warnings, Map.of()));
						}
						return doApply(s, completed.pkg(), plan).map(resolvedIds -> report(
							false, true, mode, plan, missingReferences, secrets,
							List.of(), warnings, resolvedIds));
					})))
			.onFailure(failure ->
				failure instanceof ConfigEntitySorter.CyclicDependencyException
					|| failure instanceof ConfigMatcher.AmbiguousMatchException)
			.recoverWithItem(failure -> report(
				dryRun, false, mode, null, missingReferences, List.of(),
				blockingErrors(failure), List.of(), Map.of()))
			.onFailure(failure -> constraintViolation(failure) != null)
			.recoverWithItem(failure -> {
				ApplyViolation violation = applyViolation(failure);
				return report(
					dryRun, false, mode,
					violation == null ? null : violation.plan,
					missingReferences, List.of(),
					violationErrors(constraintViolation(failure), violation),
					List.of(), Map.of());
			});
	}

	/**
	 * The blocking errors of a rejected package: one per ambiguity, or the
	 * failure message itself.
	 */
	private static List<String> blockingErrors(Throwable failure) {
		if (failure instanceof ConfigMatcher.AmbiguousMatchException ambiguous) {
			return ambiguous.getAmbiguities();
		}
		return List.of(failure.getMessage());
	}

	private Uni<Void> applyAction(
		Mutiny.Session s, ConfigEntity entity, PlannedAction action,
		Map<String, Long> resolvedIds, Map<Object, ConfigEntity> written) {

		Class<?> entityClass = action.type().getEntityType();
		String ref = action.ref();

		return switch (action.action()) {
			case SKIP -> {
				resolvedIds.put(ref, action.existingId());
				yield Uni.createFrom().voidItem();
			}
			case CREATE -> {
				Object dto = stripRedacted(
					entity.getAttributes(), entity.getRedactedFields());
				K9Entity created = toEntity(entityClass, dto);
				written.put(created, entity);
				yield wireAssociations(
						s, created, entity.getReferences(), resolvedIds, true)
					.flatMap(ignore -> s.persist(created).call(s::flush))
					.call(() -> dropAnalyzerParts(s, created))
					.invoke(() -> resolvedIds.put(ref, created.getId()));
			}
			case OVERWRITE -> s.find(entityClass, action.existingId()).flatMap(found -> {
				K9Entity target = (K9Entity) found;
				written.put(target, entity);
				Object dto = restoreRedacted(
					keepUnmanaged(entity, target), entity.getRedactedFields(), target);
				updateEntity(entityClass, target, dto);
				return wireAssociations(
						s, target, entity.getReferences(), resolvedIds, false)
					.flatMap(ignore -> s.persist(target).call(s::flush))
					.call(() -> dropAnalyzerParts(s, target))
					.invoke(() -> resolvedIds.put(ref, action.existingId()));
			});
		};
	}

	/**
	 * Only a custom analyzer can have a tokenizer, char filters and token filters.
	 * An analyzer the import leaves of another type loses them: the package may
	 * still reference them, or the analyzer may have had them at the destination
	 * while it was custom, which the references of the package never remove.
	 */
	private Uni<Void> dropAnalyzerParts(Mutiny.Session s, K9Entity entity) {
		return entity instanceof Analyzer analyzer
			? analyzerService.dropPartsUnlessCustom(s, analyzer)
			: Uni.createFrom().voidItem();
	}

	private Object bindBack(ObjectNode tree, Class<?> attributesType) {
		try {
			return objectMapper.treeToValue(tree, attributesType);
		}
		catch (JsonProcessingException e) {
			throw new IllegalStateException(
				"Unable to rebind attributes to " + attributesType.getSimpleName(), e);
		}
	}

	private Uni<Map<String, Long>> doApply(
		Mutiny.Session s, ConfigPackage pkg, ImportPlan plan) {

		Map<String, ConfigEntity> byRef = new HashMap<>();
		for (ConfigEntity entity : pkg.getEntities()) {
			byRef.put(entity.getRef(), entity);
		}
		Map<String, Long> resolvedIds = new HashMap<>();
		Map<Object, ConfigEntity> written = new IdentityHashMap<>();

		Uni<Void> chain = Uni.createFrom().voidItem();
		for (PlannedAction action : plan.getActions()) {
			ConfigEntity entity = byRef.get(action.ref());
			// The join entities have a composite key, so they never resolve an id.
			chain = chain.flatMap(ignore -> switch (action.type()) {
				case ENRICH_PIPELINE_ITEM -> rebuildEnrichPipelineItem(
					s, entity, action.action(), resolvedIds);
				case ACL_MAPPING -> rebuildAclMapping(
					s, entity, action.action(), resolvedIds);
				default -> applyAction(s, entity, action, resolvedIds, written);
			});
		}

		return chain
			.flatMap(ignore -> rebindTenantBinding(s, pkg.getMetadata(), resolvedIds))
			.replaceWith(resolvedIds)
			.onFailure(failure -> constraintViolation(failure) != null)
			.transform(failure -> new ApplyViolation(failure, plan, written));
	}

	/**
	 * The cached {@code ConfigEntityMapper.entity(...)} overload for the entity type,
	 * resolved by its return type. Resolution is by entity type, not by DTO: the
	 * overload declares in its own signature the DTO it maps.
	 */
	private Method entityMethod(Class<?> entityType) {
		return entityMethods.computeIfAbsent(entityType, type -> importMethod(
			"entity",
			m -> m.getParameterCount() == 1 && m.getReturnType() == type,
			type));
	}

	/**
	 * The cached {@code ConfigEntityMapper.update(...)} overload for the entity type,
	 * resolved by its (first) {@code @MappingTarget} parameter.
	 */
	private Method updateMethod(Class<?> entityType) {
		return updateMethods.computeIfAbsent(entityType, type -> importMethod(
			"update",
			m -> m.getParameterCount() == 2 && m.getParameterTypes()[0] == type,
			type));
	}

	/**
	 * The first {@link ConfigEntityMapper} method with the given name that matches;
	 * fails loudly when a registered exportable type has no matching overload.
	 */
	private static Method importMethod(
		String name, Predicate<Method> match, Class<?> entityType) {

		for (Method method : ConfigEntityMapper.class.getMethods()) {
			if (method.getName().equals(name) && match.test(method)) {
				return method;
			}
		}
		throw new IllegalStateException(
			"ConfigEntityMapper has no " + name + "(...) for "
				+ entityType.getSimpleName());
	}

	/**
	 * Maps the typed attributes to a transient entity through the {@code entity}
	 * overload for the entity type. That overload declares the DTO the
	 * {@code ConfigEntityType} declares, so create-only fields (e.g.
	 * {@code RAGConfiguration.type}) are mapped rather than silently narrowed.
	 */
	private K9Entity toEntity(Class<?> entityType, Object attributes) {
		try {
			return (K9Entity) entityMethod(entityType)
				.invoke(configEntityMapper, attributes);
		}
		catch (ReflectiveOperationException e) {
			throw new IllegalStateException(
				"Cannot map attributes to " + entityType.getSimpleName(), e);
		}
	}

	/**
	 * Applies the typed attributes onto an existing managed entity through the
	 * {@code update} overload for the entity type. That overload may declare the base
	 * DTO, so immutable create-only fields (e.g. {@code RAGConfiguration.type}) are
	 * simply not mapped and an overwrite never rewrites them. {@link Method#invoke}
	 * still accepts the attributes when they are a subtype of the declared DTO.
	 */
	private void updateEntity(Class<?> entityType, K9Entity target, Object attributes) {
		try {
			updateMethod(entityType).invoke(configEntityMapper, target, attributes);
		}
		catch (ReflectiveOperationException e) {
			throw new IllegalStateException(
				"Cannot update " + entityType.getSimpleName() + " from its attributes",
				e);
		}
	}

	private JsonNode parsedJson(ObjectNode tree, String field) {
		JsonNode jsonConfig = tree.get(field);
		if (jsonConfig == null || !jsonConfig.isTextual()) {
			return null;
		}
		return tryParse(jsonConfig.asText());
	}

	/**
	 * The JSON-in-a-string field a redacted path points into, e.g.
	 * {@code embeddingJsonConfig} for {@code embeddingJsonConfig.auth.token}, or
	 * {@code null} when the path names a field of its own.
	 */
	private static String jsonFieldOf(String path) {
		for (String field : JSON_FIELDS) {
			if (path.startsWith(field + ".")) {
				return field;
			}
		}
		return null;
	}

	/**
	 * Fills the attributes the package does not manage with the values the target
	 * already has, so that overwriting does not reset a field the package never
	 * wrote. A key written as {@code null} is not filled: it asks for the reset.
	 * Only plain values are copied.
	 */
	private Object keepUnmanaged(ConfigEntity entity, K9Entity target) {
		Object attributes = entity.getAttributes();
		Set<String> written = entity.getAttributeKeys();
		if (attributes == null || written == null) {
			return attributes;
		}

		ObjectNode tree = objectMapper.valueToTree(attributes);
		List<String> properties = new ArrayList<>();
		tree.fieldNames().forEachRemaining(properties::add);

		boolean filled = false;
		for (String property : properties) {
			if (written.contains(property)) {
				continue;
			}
			Optional<Object> current = plainValue(target, property);
			if (current.isPresent()) {
				tree.set(property, objectMapper.valueToTree(current.get()));
				filled = true;
			}
		}
		return filled ? bindBack(tree, attributes.getClass()) : attributes;
	}

	private static Optional<Object> plainValue(Object bean, String property) {
		String getter = "get"
			+ Character.toUpperCase(property.charAt(0)) + property.substring(1);
		try {
			Object value = bean.getClass().getMethod(getter).invoke(bean);
			boolean plain = value instanceof CharSequence
				|| value instanceof Number
				|| value instanceof Boolean
				|| value instanceof Enum<?>;
			return plain ? Optional.of(value) : Optional.empty();
		}
		catch (ReflectiveOperationException e) {
			return Optional.empty();
		}
	}

	/**
	 * Rebinds the tenant's {@code TenantBinding} (row id 1) to the imported bucket
	 * and models resolved from the package metadata, leaving {@code virtualHost}
	 * untouched. Missing or unresolved pointers are left as they are.
	 */
	private Uni<Void> rebindTenantBinding(
		Mutiny.Session s, ConfigMetadata metadata, Map<String, Long> resolvedIds) {

		if (metadata == null) {
			return Uni.createFrom().voidItem();
		}

		Long bucketId = resolvedIds.get(metadata.getActiveBucketRef());
		Long embeddingId = resolvedIds.get(metadata.getEnabledEmbeddingModelRef());
		Long llmId = resolvedIds.get(metadata.getEnabledLargeLanguageModelRef());

		if (bucketId == null && embeddingId == null && llmId == null) {
			return Uni.createFrom().voidItem();
		}

		return s.find(TenantBinding.class, 1L).flatMap(tenantBinding -> {
			if (tenantBinding == null) {
				return Uni.createFrom().voidItem();
			}
			if (bucketId != null) {
				tenantBinding.setBucket(s.getReference(Bucket.class, bucketId));
			}
			if (embeddingId != null) {
				tenantBinding.setEmbeddingModel(
					s.getReference(EmbeddingModel.class, embeddingId));
			}
			if (llmId != null) {
				tenantBinding.setLargeLanguageModel(
					s.getReference(LargeLanguageModel.class, llmId));
			}
			return s.persist(tenantBinding).call(s::flush);
		});
	}

	/**
	 * Writes an ACL mapping as planned: created from its resolved endpoints,
	 * overwritten in place, or left untouched on {@code SKIP}.
	 */
	private Uni<Void> rebuildAclMapping(
		Mutiny.Session s, ConfigEntity entity, PlannedAction.Action action,
		Map<String, Long> resolvedIds) {

		Long pluginDriverId = endpoint(entity, "pluginDriver", resolvedIds);
		Long docTypeFieldId = endpoint(entity, "docTypeField", resolvedIds);
		var userField =
			((AclMappingRepresentation) entity.getAttributes()).getUserField();
		PluginDriverDocTypeFieldKey key =
			PluginDriverDocTypeFieldKey.of(pluginDriverId, docTypeFieldId);

		return switch (action) {
			case SKIP -> Uni.createFrom().voidItem();
			case CREATE -> {
				AclMapping mapping = new AclMapping();
				mapping.setKey(key);
				mapping.setPluginDriver(
					s.getReference(PluginDriver.class, pluginDriverId));
				mapping.setDocTypeField(
					s.getReference(DocTypeField.class, docTypeFieldId));
				mapping.setUserField(userField);
				yield s.persist(mapping).call(s::flush);
			}
			case OVERWRITE -> s.find(AclMapping.class, key).flatMap(existing -> {
				existing.setUserField(userField);
				return s.persist(existing).call(s::flush);
			});
		};
	}

	/**
	 * Writes a pipeline item as planned: created from its resolved endpoints,
	 * overwritten in place, or left untouched on {@code SKIP}.
	 */
	private Uni<Void> rebuildEnrichPipelineItem(
		Mutiny.Session s, ConfigEntity entity, PlannedAction.Action action,
		Map<String, Long> resolvedIds) {

		Long pipelineId = endpoint(entity, "enrichPipeline", resolvedIds);
		Long itemId = endpoint(entity, "enrichItem", resolvedIds);
		Float weight =
			((EnrichPipelineItemRepresentation) entity.getAttributes()).getWeight();
		EnrichPipelineItemKey key = EnrichPipelineItemKey.of(pipelineId, itemId);

		return switch (action) {
			case SKIP -> Uni.createFrom().voidItem();
			case CREATE -> {
				EnrichPipelineItem item = new EnrichPipelineItem();
				item.setKey(key);
				item.setEnrichPipeline(
					s.getReference(EnrichPipeline.class, pipelineId));
				item.setEnrichItem(s.getReference(EnrichItem.class, itemId));
				item.setWeight(weight);
				yield s.persist(item).call(s::flush);
			}
			case OVERWRITE -> s.find(EnrichPipelineItem.class, key).flatMap(existing -> {
				existing.setWeight(weight);
				return s.persist(existing).call(s::flush);
			});
		};
	}

	private List<Long> resolveReferences(
		K9Entity entity, String relationship, List<String> handles,
		Map<String, Long> resolvedIds) {

		List<Long> ids = new ArrayList<>();
		if (handles != null) {
			for (String handle : handles) {
				Long id = resolvedIds.get(handle);
				if (id != null) {
					ids.add(id);
				}
				else {
					warnUnresolved(entity, relationship, handle);
				}
			}
		}
		return ids;
	}

	/**
	 * Restores the target's current secret values into the incoming attributes so
	 * an overwrite keeps existing secrets: top-level fields are copied from the
	 * target entity, and placeholders nested in {@code jsonConfig} are replaced with
	 * the target's values at the same position.
	 */
	private Object restoreRedacted(
		Object attributes, List<String> redactedFields, K9Entity target) {

		if (redactedFields == null || redactedFields.isEmpty()) {
			return attributes;
		}

		ObjectNode tree = objectMapper.valueToTree(attributes);
		Set<String> redactedJsonFields = new LinkedHashSet<>();
		for (String path : redactedFields) {
			String jsonField = jsonFieldOf(path);
			if (jsonField != null) {
				redactedJsonFields.add(jsonField);
			}
			else {
				Object value = readProperty(target, path);
				if (value == null) {
					tree.remove(path);
				}
				else {
					tree.set(path, objectMapper.valueToTree(value));
				}
			}
		}
		for (String jsonField : redactedJsonFields) {
			JsonNode config = parsedJson(tree, jsonField);
			if (config != null) {
				Object targetConfig = readProperty(target, jsonField);
				JsonNode targetTree = targetConfig == null
					? null
					: tryParse(targetConfig.toString());
				restorePlaceholders(config, targetTree);
				tree.put(jsonField, writeString(config));
			}
		}
		return bindBack(tree, attributes.getClass());
	}

	/**
	 * On create the entity is transient, so a fresh collection is set directly; on
	 * overwrite the managed collection is fetched, then replaced in place so
	 * Hibernate can compute the difference at flush. An overwrite whose targets
	 * are not {@code complete} (some handle did not resolve) keeps the collection
	 * as it is, but still fetches it: validators read it at flush, and a reactive
	 * session cannot load it lazily.
	 */
	@SuppressWarnings("unchecked")
	private Uni<Void> setCollection(
		Mutiny.Session s, K9Entity entity, Field field, List<Object> targets,
		boolean isNew, boolean complete) {

		if (isNew) {
			setField(entity, field, newCollection(field, targets));
			return Uni.createFrom().voidItem();
		}

		Object current = getField(entity, field);
		if (current == null) {
			setField(entity, field, newCollection(field, targets));
			return Uni.createFrom().voidItem();
		}
		return s.fetch(current).invoke(fetched -> {
			if (complete) {
				Collection<Object> collection = (Collection<Object>) fetched;
				collection.clear();
				collection.addAll(targets);
			}
		}).replaceWithVoid();
	}

	/**
	 * Removes the redacted values from the attributes so the placeholder is never
	 * persisted on create: top-level fields are dropped and secrets nested in
	 * {@code jsonConfig} keep their key with an empty value, so the config
	 * still matches the shape the connector expects.
	 */
	private Object stripRedacted(Object attributes, List<String> redactedFields) {
		if (redactedFields == null || redactedFields.isEmpty()) {
			return attributes;
		}

		ObjectNode tree = objectMapper.valueToTree(attributes);
		Set<String> redactedJsonFields = new LinkedHashSet<>();
		for (String path : redactedFields) {
			String jsonField = jsonFieldOf(path);
			if (jsonField != null) {
				redactedJsonFields.add(jsonField);
			}
			else {
				tree.remove(path);
			}
		}
		for (String jsonField : redactedJsonFields) {
			JsonNode config = parsedJson(tree, jsonField);
			if (config != null) {
				stripPlaceholders(config);
				tree.put(jsonField, writeString(config));
			}
		}
		return bindBack(tree, attributes.getClass());
	}

	private JsonNode tryParse(String json) {
		try {
			return objectMapper.readTree(json);
		}
		catch (JsonProcessingException e) {
			return null;
		}
	}

	/**
	 * (Re)wires every owning association of the entity from the package references
	 * to the real target ids resolved so far. To-one fields are set to a reference
	 * proxy; to-many collections are replaced with the loaded targets (fetched
	 * first when overwriting a managed collection). Handles that resolve to nothing
	 * (targets outside the package) are skipped. A target outside the package was
	 * not carried, not removed: on overwrite, a to-one or to-many association with
	 * such a handle keeps its current value instead of losing the missing target.
	 */
	private Uni<Void> wireAssociations(
		Mutiny.Session s, K9Entity entity, Map<String, List<String>> references,
		Map<String, Long> resolvedIds, boolean isNew) {

		if (references == null || references.isEmpty()) {
			return Uni.createFrom().voidItem();
		}

		Uni<Void> chain = Uni.createFrom().voidItem();
		for (Map.Entry<String, List<String>> reference : references.entrySet()) {
			Field field = findField(entity.getClass(), reference.getKey());
			if (field == null) {
				continue;
			}
			List<String> handles = reference.getValue();

			if (Collection.class.isAssignableFrom(field.getType())) {
				List<Long> ids = resolveReferences(
					entity, reference.getKey(), handles, resolvedIds);
				boolean complete = handles == null || ids.size() == handles.size();
				chain = chain.flatMap(ignore -> loadTargets(s, elementType(field), ids)
					.flatMap(targets ->
						setCollection(s, entity, field, targets, isNew, complete)));
			}
			else if (handles != null && !handles.isEmpty()) {
				String handle = handles.get(0);
				Long id = resolvedIds.get(handle);
				if (id != null) {
					Class<?> targetType = field.getType();
					// Load, don't just reference: the target's scalars may be read
					// after wiring (e.g. DocTypeField.getPath builds the path from
					// docType.getName() at the first read), and a reactive session
					// cannot lazily fetch a bare reference proxy.
					chain = chain.flatMap(ignore -> s.find(targetType, id)
						.invoke(target -> setField(entity, field, target))
						.replaceWithVoid());
				}
				else {
					warnUnresolved(entity, reference.getKey(), handle);
				}
			}
		}
		return chain;
	}

	private String writeString(JsonNode node) {
		try {
			return objectMapper.writeValueAsString(node);
		}
		catch (JsonProcessingException e) {
			throw new IllegalStateException("Unable to re-serialize jsonConfig", e);
		}
	}

	/**
	 * Assembles the report, deriving the actions and counts from the plan (empty
	 * when the plan could not be produced, e.g. a cyclic package). The plan covers
	 * every package entity, join entities included, so a dry-run reports the same
	 * counts as the apply it previews.
	 */
	private static ImportReport report(
		boolean dryRun, boolean applied, ImportMode mode, ImportPlan plan,
		List<MissingReference> missingReferences,
		List<SecretToReenter> secretsToReenter, List<String> blockingErrors,
		List<String> warnings, Map<String, Long> resolvedIds) {

		List<PlannedAction> actions = plan == null ? List.of() : plan.getActions();
		int created =
			plan == null ? 0 : (int) plan.count(PlannedAction.Action.CREATE);
		int overwritten =
			plan == null ? 0 : (int) plan.count(PlannedAction.Action.OVERWRITE);
		int skipped =
			plan == null ? 0 : (int) plan.count(PlannedAction.Action.SKIP);

		return new ImportReport(
			dryRun, applied, mode, actions, created, overwritten, skipped,
			missingReferences, secretsToReenter, blockingErrors, warnings, resolvedIds);
	}

	/**
	 * Every reference in the package whose target handle is not itself a package
	 * entity: the dangling edges a shallow (or hand-crafted) package carries.
	 */
	private static List<MissingReference> missingReferences(ConfigPackage pkg) {
		Set<String> present = new HashSet<>();
		for (ConfigEntity entity : pkg.getEntities()) {
			present.add(entity.getRef());
		}

		List<MissingReference> missing = new ArrayList<>();
		for (ConfigEntity entity : pkg.getEntities()) {
			Map<String, List<String>> references = entity.getReferences();
			if (references == null) {
				continue;
			}
			for (Map.Entry<String, List<String>> reference : references.entrySet()) {
				List<String> handles = reference.getValue();
				if (handles == null) {
					continue;
				}
				for (String handle : handles) {
					if (handle != null && !present.contains(handle)) {
						missing.add(new MissingReference(
							entity.getRef(), entity.getKey(), reference.getKey(),
							handle));
					}
				}
			}
		}
		return missing;
	}

	/**
	 * The redacted secrets the operator must re-enter: only entities being created
	 * (on overwrite the target keeps its current secret) that carry redacted
	 * fields. Join entities carry no secrets, so they never match.
	 */
	private static List<SecretToReenter> secretsToReenter(
		ConfigPackage pkg, ImportPlan plan) {

		Map<String, PlannedAction> byRef = plan.byRef();

		List<SecretToReenter> secrets = new ArrayList<>();
		for (ConfigEntity entity : pkg.getEntities()) {
			List<String> redactedFields = entity.getRedactedFields();
			if (redactedFields == null || redactedFields.isEmpty()) {
				continue;
			}
			PlannedAction action = byRef.get(entity.getRef());
			if (action != null && action.action() == PlannedAction.Action.CREATE) {
				secrets.add(new SecretToReenter(
					entity.getRef(), entity.getKey(), entity.getType(),
					redactedFields));
			}
		}
		return secrets;
	}

	/**
	 * The entities the plan would create without a target for a required
	 * association: no handle of that reference is in the package, so the entity
	 * would fail validation when written. Join entities are planned from their
	 * endpoints, so they never match.
	 */
	private static List<String> blockingErrors(ConfigPackage pkg, ImportPlan plan) {
		Map<String, PlannedAction> byRef = plan.byRef();

		List<String> errors = new ArrayList<>();
		for (ConfigEntity entity : pkg.getEntities()) {
			Class<?> entityClass = entity.getType().getEntityType();
			PlannedAction action = byRef.get(entity.getRef());
			if (action == null
				|| action.action() != PlannedAction.Action.CREATE
				|| ConfigMatcher.isJoinEntity(entityClass)) {

				continue;
			}
			Map<String, List<String>> references = entity.getReferences();
			for (String relationship : requiredAssociations(entityClass)) {
				List<String> handles =
					references == null ? null : references.get(relationship);
				if (handles == null) {
					handles = List.of();
				}
				if (handles.stream().noneMatch(byRef::containsKey)) {
					errors.add(String.format(
						"%s (%s): the required reference '%s' has no target in the "
							+ "package: %s",
						entity.getRef(), entity.getKey(), relationship, handles));
				}
			}
		}
		return errors;
	}

	/**
	 * Completes the analyzers the import writes whose type the package declares
	 * only once: an analyzer without a type takes the one of its jsonConfig, and
	 * a jsonConfig without a type, or null, gets the one of its analyzer.
	 * Packages exported before the type was required in the jsonConfig have
	 * them. Two different types, a jsonConfig that is not a JSON object, or a
	 * field the package does not write are left to {@link #analyzerTypeErrors}.
	 * The given package is not changed: the completed analyzers are copies.
	 *
	 * @return the package to write, and one warning per completed analyzer
	 */
	private CompletedPackage completeAnalyzerTypes(ConfigPackage pkg, ImportPlan plan) {
		Map<String, PlannedAction> byRef = plan.byRef();

		List<ConfigEntity> entities = new ArrayList<>();
		List<String> warnings = new ArrayList<>();
		for (ConfigEntity entity : pkg.getEntities()) {
			PlannedAction action = byRef.get(entity.getRef());
			ObjectNode jsonConfig = action == null
				|| action.action() == PlannedAction.Action.SKIP
				|| !(entity.getAttributes() instanceof AnalyzerDTO attributes)
				? null
				: jsonConfigObject(attributes.getJsonConfig());
			if (jsonConfig == null) {
				entities.add(entity);
				continue;
			}

			AnalyzerDTO analyzer = (AnalyzerDTO) objectMapper.convertValue(
				entity.getAttributes(), entity.getAttributes().getClass());
			String type = analyzer.getType();
			JsonNode declared = jsonConfig.get("type");
			boolean typeMissing = type == null || type.isBlank();
			boolean declaredMissing = declared == null || declared.isNull()
				|| (declared.isTextual() && declared.asText().isEmpty());

			if (typeMissing && !declaredMissing && declared.isTextual()
				&& writes(entity, "type")) {

				analyzer.setType(declared.asText());
				warnings.add(String.format(
					"%s (%s): the analyzer has no type, so it takes [%s] from its "
						+ "jsonConfig",
					entity.getRef(), entity.getKey(), analyzer.getType()));
			}
			else if (!typeMissing && declaredMissing && writes(entity, "jsonConfig")) {
				analyzer.setJsonConfig(jsonConfig.put("type", type).toString());
				warnings.add(String.format(
					"%s (%s): the jsonConfig of the analyzer does not declare its "
						+ "type, so [%s] is added to it",
					entity.getRef(), entity.getKey(), type));
			}
			else {
				entities.add(entity);
				continue;
			}

			ConfigEntity completed = new ConfigEntity(
				entity.getRef(), entity.getType(), entity.getKey(), analyzer,
				entity.getReferences(), entity.getRedactedFields());
			completed.setAttributeKeys(entity.getAttributeKeys());
			entities.add(completed);
		}
		return new CompletedPackage(
			new ConfigPackage(pkg.getSchemaVersion(), pkg.getMetadata(), entities),
			warnings);
	}

	/**
	 * A package with its analyzers completed, and one warning per completed
	 * analyzer.
	 */
	private record CompletedPackage(ConfigPackage pkg, List<String> warnings) {}

	/**
	 * Tells whether the package writes an attribute of the entity: a key missing
	 * from a package that was read is a field the package does not manage.
	 */
	private static boolean writes(ConfigEntity entity, String attribute) {
		return entity.getAttributeKeys() == null
			|| entity.getAttributeKeys().contains(attribute);
	}

	/**
	 * The jsonConfig of an analyzer as a JSON object: empty when the jsonConfig
	 * is missing, {@code null} when it is not a JSON object.
	 */
	private ObjectNode jsonConfigObject(String jsonConfig) {
		if (jsonConfig == null || jsonConfig.isBlank()) {
			return objectMapper.createObjectNode();
		}

		try {
			return objectMapper.readTree(jsonConfig) instanceof ObjectNode object
				? object
				: null;
		}
		catch (JsonProcessingException e) {
			return null;
		}
	}

	/**
	 * One error per analyzer the import would write with a jsonConfig that does
	 * not declare its type: OpenSearch takes the type of an analyzer from its
	 * jsonConfig, so the two must agree.
	 */
	private static List<String> analyzerTypeErrors(ConfigPackage pkg, ImportPlan plan) {
		Map<String, PlannedAction> byRef = plan.byRef();

		List<String> errors = new ArrayList<>();
		for (ConfigEntity entity : pkg.getEntities()) {
			PlannedAction action = byRef.get(entity.getRef());
			if (action == null
				|| action.action() == PlannedAction.Action.SKIP
				|| !(entity.getAttributes() instanceof AnalyzerDTO analyzer)
				|| AnalyzerService.declaresType(analyzer.getType(), analyzer.getJsonConfig())) {

				continue;
			}
			errors.add(String.format(
				"%s (%s): %s",
				entity.getRef(), entity.getKey(),
				InvalidAnalyzerConfigurationException
					.typeNotInJsonConfig(analyzer.getName(), analyzer.getType())
					.getMessage()));
		}
		return errors;
	}

	/**
	 * One warning per analyzer the import writes with a type other than custom
	 * while the package gives it a tokenizer, char filters or token filters: the
	 * import drops them, since only a custom analyzer can have them.
	 */
	private static List<String> droppedAnalyzerParts(ConfigPackage pkg, ImportPlan plan) {
		Map<String, PlannedAction> byRef = plan.byRef();

		List<String> warnings = new ArrayList<>();
		for (ConfigEntity entity : pkg.getEntities()) {
			PlannedAction action = byRef.get(entity.getRef());
			if (action == null
				|| action.action() == PlannedAction.Action.SKIP
				|| !(entity.getAttributes() instanceof AnalyzerDTO analyzer)
				|| AnalyzerService.isCustom(analyzer.getType())) {

				continue;
			}
			Map<String, List<String>> references = entity.getReferences();
			boolean hasParts = references != null && ANALYZER_PARTS.stream()
				.map(references::get)
				.anyMatch(handles -> handles != null && !handles.isEmpty());
			if (hasParts) {
				warnings.add(String.format(
					"%s (%s): the analyzer is of type [%s], so its tokenizer, char "
						+ "filters and token filters are not imported: only a custom "
						+ "analyzer can have them",
					entity.getRef(), entity.getKey(), analyzer.getType()));
			}
		}
		return warnings;
	}

	/**
	 * The bean validation failure behind an apply error, or {@code null}: Hibernate
	 * may wrap the {@link ConstraintViolationException} raised when an entity is
	 * written.
	 */
	private static ConstraintViolationException constraintViolation(Throwable failure) {
		for (Throwable cause = failure; cause != null; cause = cause.getCause()) {
			if (cause instanceof ConstraintViolationException violation) {
				return violation;
			}
		}
		return null;
	}

	/**
	 * The {@link ApplyViolation} in the cause chain of an apply error, or
	 * {@code null} when the violation was raised outside the apply of the plan.
	 */
	private static ApplyViolation applyViolation(Throwable failure) {
		for (Throwable cause = failure; cause != null; cause = cause.getCause()) {
			if (cause instanceof ApplyViolation violation) {
				return violation;
			}
		}
		return null;
	}

	private static Class<?> elementType(Field field) {
		Type generic = field.getGenericType();
		if (generic instanceof ParameterizedType parameterized) {
			Type[] arguments = parameterized.getActualTypeArguments();
			if (arguments.length == 1 && arguments[0] instanceof Class<?> element) {
				return element;
			}
		}
		throw new IllegalStateException(
			"Cannot resolve element type of collection field " + field);
	}

	private static Long endpoint(
		ConfigEntity entity, String relationship, Map<String, Long> resolvedIds) {

		Map<String, List<String>> references = entity.getReferences();
		if (references == null) {
			return null;
		}
		List<String> handles = references.get(relationship);
		if (handles == null || handles.isEmpty()) {
			return null;
		}
		return resolvedIds.get(handles.get(0));
	}

	private static Field findField(Class<?> type, String name) {
		for (Class<?> c = type; c != null && c != Object.class; c = c.getSuperclass()) {
			try {
				return c.getDeclaredField(name);
			}
			catch (NoSuchFieldException ignored) {
				// try the superclass
			}
		}
		return null;
	}

	private static Object getField(Object target, Field field) {
		try {
			field.setAccessible(true);
			return field.get(target);
		}
		catch (IllegalAccessException e) {
			throw new IllegalStateException("Cannot read field " + field, e);
		}
	}

	private static boolean isPlaceholder(JsonNode node) {
		return node != null && node.isTextual()
			&& ConfigRedactor.PLACEHOLDER.equals(node.asText());
	}

	/**
	 * Loads the targets of a to-many in one query. Load, don't just reference: a
	 * validator of the owner may read them when it is written (e.g. the type of the
	 * autocomplete fields), and a reactive session cannot lazily fetch a bare
	 * reference to a target that nothing else loaded, such as a skipped one.
	 */
	@SuppressWarnings("unchecked")
	private static Uni<List<Object>> loadTargets(
		Mutiny.Session s, Class<?> elementType, List<Long> ids) {

		if (ids.isEmpty()) {
			return Uni.createFrom().item(List.of());
		}
		return s.find((Class<Object>) elementType, ids.toArray());
	}

	private static Collection<Object> newCollection(Field field, List<Object> targets) {
		Collection<Object> collection = Set.class.isAssignableFrom(field.getType())
			? new LinkedHashSet<>()
			: new ArrayList<>();
		collection.addAll(targets);
		return collection;
	}

	private static Object readProperty(Object bean, String property) {
		String getter = "get"
			+ Character.toUpperCase(property.charAt(0)) + property.substring(1);
		try {
			Method method = bean.getClass().getMethod(getter);
			return method.invoke(bean);
		}
		catch (ReflectiveOperationException e) {
			throw new IllegalStateException(
				"Cannot read '" + property + "' from "
					+ bean.getClass().getSimpleName(), e);
		}
	}

	/**
	 * The associations an entity cannot be written without: to-one fields marked
	 * {@code @NotNull} and to-many fields marked {@code @NotEmpty}. A to-many
	 * marked only {@code @NotNull} is satisfied by an empty collection.
	 */
	private static List<String> requiredAssociations(Class<?> entityClass) {
		List<String> required = new ArrayList<>();
		for (Class<?> c = entityClass; c != null && c != Object.class; c = c.getSuperclass()) {
			for (Field field : c.getDeclaredFields()) {
				boolean toOne = field.isAnnotationPresent(ManyToOne.class)
					|| field.isAnnotationPresent(OneToOne.class);
				boolean toMany = field.isAnnotationPresent(OneToMany.class)
					|| field.isAnnotationPresent(ManyToMany.class);
				if ((toOne && field.isAnnotationPresent(NotNull.class))
					|| (toMany && field.isAnnotationPresent(NotEmpty.class))) {

					required.add(field.getName());
				}
			}
		}
		return required;
	}

	private static void restorePlaceholders(JsonNode source, JsonNode target) {
		if (source.isObject()) {
			ObjectNode object = (ObjectNode) source;
			List<String> names = new ArrayList<>();
			object.fieldNames().forEachRemaining(names::add);
			for (String name : names) {
				JsonNode value = object.get(name);
				JsonNode targetValue =
					target != null && target.isObject() ? target.get(name) : null;
				if (isPlaceholder(value)) {
					if (targetValue != null && !targetValue.isNull()) {
						object.set(name, targetValue);
					}
					else {
						object.put(name, "");
					}
				}
				else {
					restorePlaceholders(value, targetValue);
				}
			}
		}
		else if (source.isArray()) {
			ArrayNode array = (ArrayNode) source;
			for (int i = 0; i < array.size(); i++) {
				JsonNode targetValue = target != null && target.isArray()
					&& i < target.size() ? target.get(i) : null;
				restorePlaceholders(array.get(i), targetValue);
			}
		}
	}

	private static void setField(Object target, Field field, Object value) {
		try {
			field.setAccessible(true);
			field.set(target, value);
		}
		catch (IllegalAccessException e) {
			throw new IllegalStateException("Cannot set field " + field, e);
		}
	}

	private static void stripPlaceholders(JsonNode node) {
		if (node.isObject()) {
			ObjectNode object = (ObjectNode) node;
			List<String> names = new ArrayList<>();
			object.fieldNames().forEachRemaining(names::add);
			for (String name : names) {
				JsonNode value = object.get(name);
				if (isPlaceholder(value)) {
					object.put(name, "");
				}
				else {
					stripPlaceholders(value);
				}
			}
		}
		else if (node.isArray()) {
			for (JsonNode element : node) {
				stripPlaceholders(element);
			}
		}
	}

	/**
	 * One blocking error per violation, naming the entity class and, for a
	 * property constraint, the property. When the violated bean is one of the
	 * package entities being written, the error is prefixed with its ref and key:
	 * the violation can surface at a later flush than the write that caused it, so
	 * the bean, not the action in progress, says which entity failed.
	 */
	private static List<String> violationErrors(
		ConstraintViolationException exception, ApplyViolation applied) {

		List<String> errors = new ArrayList<>();
		for (ConstraintViolation<?> violation : exception.getConstraintViolations()) {
			String property = violation.getPropertyPath().toString();
			String target = violation.getRootBeanClass().getSimpleName()
				+ (property.isEmpty() ? "" : "." + property);
			ConfigEntity entity =
				applied == null ? null : applied.written.get(violation.getRootBean());
			String prefix = entity == null
				? ""
				: entity.getRef() + " (" + entity.getKey() + "): ";
			errors.add(
				prefix + "Validation failed on " + target + ": "
					+ violation.getMessage());
		}
		return errors;
	}

	private static void warnUnresolved(
		K9Entity entity, String relationship, String handle) {

		log.warnf(
			"Import: reference '%s' -> '%s' on %s could not be resolved "
				+ "(target not in package); skipping",
			relationship, handle, entity.getClass().getSimpleName());
	}

	/**
	 * A validation failure raised while applying the plan, carrying the plan and
	 * the package entities written so far, so the report can name what failed and
	 * what was about to happen.
	 */
	private static final class ApplyViolation extends RuntimeException {

		private final ImportPlan plan;
		private final Map<Object, ConfigEntity> written;

		private ApplyViolation(
			Throwable cause, ImportPlan plan, Map<Object, ConfigEntity> written) {

			super(cause);
			this.plan = plan;
			this.written = written;
		}

	}

}
