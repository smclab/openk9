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

package io.openk9.datasource.service;

import java.util.ArrayList;
import java.util.Collection;
import java.util.List;
import java.util.Objects;
import java.util.Set;
import java.util.function.Function;
import java.util.stream.Collectors;

import io.openk9.datasource.mapper.BucketResourceMapper;
import io.openk9.datasource.model.Sorting_;
import io.openk9.datasource.model.TenantBinding_;
import io.openk9.datasource.model.TokenTab;
import io.openk9.datasource.model.TokenTab_;
import io.openk9.datasource.model.util.K9Entity;
import io.openk9.datasource.web.dto.TabResponseDTO;
import jakarta.enterprise.context.ApplicationScoped;
import jakarta.inject.Inject;
import jakarta.persistence.criteria.CriteriaBuilder;
import jakarta.persistence.criteria.CriteriaQuery;
import jakarta.persistence.criteria.Fetch;
import jakarta.persistence.criteria.Join;
import jakarta.persistence.criteria.JoinType;
import jakarta.persistence.criteria.Root;
import jakarta.persistence.criteria.Subquery;
import jakarta.validation.ValidationException;
import jakarta.ws.rs.NotFoundException;

import io.openk9.common.graphql.SortBy;
import io.openk9.common.graphql.util.relay.Connection;
import io.openk9.datasource.index.IndexService;
import io.openk9.datasource.index.response.CatResponse;
import io.openk9.datasource.mapper.BucketMapper;
import io.openk9.datasource.model.Autocomplete;
import io.openk9.datasource.model.Autocorrection;
import io.openk9.datasource.model.Bucket;
import io.openk9.datasource.model.Bucket_;
import io.openk9.datasource.model.DataIndex;
import io.openk9.datasource.model.DataIndex_;
import io.openk9.datasource.model.Datasource;
import io.openk9.datasource.model.Datasource_;
import io.openk9.datasource.model.Language;
import io.openk9.datasource.model.QueryAnalysis;
import io.openk9.datasource.model.RAGConfiguration;
import io.openk9.datasource.model.RAGType;
import io.openk9.datasource.model.SearchConfig;
import io.openk9.datasource.model.Sorting;
import io.openk9.datasource.model.SuggestionCategory;
import io.openk9.datasource.model.SuggestionCategory_;
import io.openk9.datasource.model.Tab;
import io.openk9.datasource.model.Tab_;
import io.openk9.datasource.model.TenantBinding;
import io.openk9.datasource.model.dto.base.BucketDTO;
import io.openk9.datasource.model.dto.request.BucketWithListsDTO;
import io.openk9.datasource.resource.util.Filter;
import io.openk9.datasource.resource.util.Page;
import io.openk9.datasource.resource.util.Pageable;
import io.openk9.datasource.service.util.Tuple2;

import io.smallrye.mutiny.Uni;
import io.smallrye.mutiny.groups.UniJoin;
import org.hibernate.reactive.mutiny.Mutiny;
import org.jboss.logging.Logger;

@ApplicationScoped
public class BucketService extends BaseK9EntityService<Bucket, BucketDTO> {

	private static final String DEFAULT_LANGUAGE_NOT_AVAILABLE =
		"the default language must be one of the languages associated to the bucket: " +
		"associate it to the bucket first";

	@Inject
	AutocompleteService autocompleteService;
	@Inject
	AutocorrectionService autocorrectionService;
	@Inject
	DatasourceService datasourceService;
	@Inject
	IndexService indexService;
	 @Inject
	 LanguageService languageService;
	@Inject
	Logger logger;
	@Inject
	QueryAnalysisService queryAnalysisService;
	@Inject
	RAGConfigurationService ragConfigurationService;
	@Inject
	SearchConfigService searchConfigService;
	@Inject
	SortingService sortingService;
	@Inject
	SuggestionCategoryService suggestionCategoryService;
	@Inject
	TabService tabService;
	@Inject
	TranslationService translationService;

	@Inject
	BucketResourceMapper bucketResourceMapper;

	 BucketService(BucketMapper mapper) {
		 this.mapper = mapper;
	}

	private static boolean containsLanguage(
		Collection<Language> languages, long languageId) {

		return languages.stream()
			.anyMatch(language -> Objects.equals(language.getId(), languageId));
	}

	/**
	 * Tells whether a default language can be applied to a bucket whose final set of
	 * associated languages is {@code availableLanguageIds}. A bucket without a default
	 * language is always coherent.
	 */
	private static boolean isDefaultLanguageAvailable(
		Long defaultLanguageId, Collection<Long> availableLanguageIds) {

		return defaultLanguageId == null
			|| (availableLanguageIds != null
				&& availableLanguageIds.contains(defaultLanguageId));
	}

	private static <T> Uni<T> consumeExistedIndexNames(
		Function<List<String>, Uni<T>> mapper, T defaultValue,
		List<io.smallrye.mutiny.tuples.Tuple2<Boolean, String>> listT) {

		List<String> existIndexName = new ArrayList<>();

		for (io.smallrye.mutiny.tuples.Tuple2<Boolean, String> t2 : listT) {
			if (t2.getItem1()) {
				existIndexName.add(t2.getItem2());
			}
		}

		if (existIndexName.isEmpty()) {
			return Uni.createFrom().item(defaultValue);
		}

		return mapper.apply(existIndexName);
	}

	public Uni<Tuple2<Bucket, Datasource>> addDatasource(long bucketId, long datasourceId) {

		return sessionFactory.withTransaction((s, tr) -> findById(s, bucketId)
			.onItem()
			.ifNotNull()
			.transformToUni(bucket -> datasourceService.findById(s, datasourceId)
				.onItem()
				.ifNotNull()
				.transformToUni(datasource -> s.fetch(datasource.getBuckets()).flatMap(buckets -> {
					if (buckets.add(bucket)) {
						datasource.setBuckets(buckets);
						return persist(s, datasource).map(newD -> Tuple2.of(bucket, newD));
					}
					return Uni.createFrom().nullItem();
				}))));

	}

	public Uni<Tuple2<Bucket, Language>> addLanguage(long bucketId, long languageId) {
		return sessionFactory.withTransaction((s, tr) -> findById(s, bucketId)
			.onItem()
			.ifNotNull()
			.transformToUni(bucket -> languageService.findById(s, languageId)
				.onItem()
				.ifNotNull()
				.transformToUni(language ->
					s.fetch(bucket.getAvailableLanguages())
						.onItem()
						.ifNotNull()
						.transformToUni(languages -> {

							if (bucket.addLanguage(
								languages, language)) {

								return persist(s, bucket)
									.map(newSC -> Tuple2.of(newSC, null));
							}

							return Uni.createFrom().nullItem();

						})
				)
			));
	}

	public Uni<Tuple2<Bucket, Sorting>> addSortingToBucket(long id, long sortingId) {

		return sessionFactory.withTransaction((s, tr) -> findById(s, id)
			.onItem()
			.ifNotNull()
			.transformToUni(bucket -> sortingService.findById(s, sortingId)
				.onItem()
				.ifNotNull()
				.transformToUni(sorting ->
					s.fetch(bucket.getSortings())
						.onItem()
						.ifNotNull()
						.transformToUni(sortings -> {

							if (sortings.add(sorting)) {

								bucket.setSortings(sortings);

								return persist(s, bucket)
									.map(newSC -> Tuple2.of(newSC, sorting));
							}

							return Uni.createFrom().nullItem();

						})
				)
			));
	}

	public Uni<Tuple2<Bucket, SuggestionCategory>> addSuggestionCategory(long bucketId, long suggestionCategoryId) {
		return sessionFactory.withTransaction((s, tr) -> findById(s, bucketId)
			.onItem()
			.ifNotNull()
			.transformToUni(bucket -> suggestionCategoryService.findById(s, suggestionCategoryId)
				.onItem()
				.ifNotNull()
				.transformToUni(suggestionCategory ->
					s.fetch(bucket.getSuggestionCategories())
						.onItem()
						.ifNotNull()
						.transformToUni(suggestionCategories -> {

							if (bucket.addSuggestionCategory(
								suggestionCategories, suggestionCategory)) {

								return persist(s, bucket)
									.map(newSC -> Tuple2.of(newSC, null));
							}

							return Uni.createFrom().nullItem();

						})
				)
			));
	}

	public Uni<Tuple2<Bucket, Tab>> addTabToBucket(long id, long tabId) {

		return sessionFactory.withTransaction((s, tr) -> findById(s, id)
			.onItem()
			.ifNotNull()
			.transformToUni(bucket -> tabService.findById(s, tabId)
				.onItem()
				.ifNotNull()
				.transformToUni(tab ->
					s.fetch(bucket.getTabs())
						.onItem()
						.ifNotNull()
						.transformToUni(tabs -> {

							if (tabs.add(tab)) {

								bucket.setTabs(tabs);

								return persist(s, bucket)
									.map(newSC -> Tuple2.of(newSC, tab));
							}

							return Uni.createFrom().nullItem();

						})
				)
			));
	}

	public Uni<Tuple2<Bucket, Autocomplete>> bindAutocomplete(long bucketId, long autocompleteId) {
		return sessionFactory.withTransaction((s, tr) -> findById(s, bucketId)
			.onItem()
			.ifNotNull()
			.transformToUni(bucket -> autocompleteService.findById(s, autocompleteId)
				.onItem()
				.ifNotNull()
				.transformToUni(autocomplete -> {
					bucket.setAutocomplete(autocomplete);
					return persist(s, bucket).map(t -> Tuple2.of(t, autocomplete));
				})
			)
		);
	}

	public Uni<Tuple2<Bucket, Autocorrection>> bindAutocorrection(long bucketId, long autocorrectionId) {
		return sessionFactory.withTransaction((s, tr) -> findById(s, bucketId)
			.onItem()
			.ifNotNull()
			.transformToUni(bucket -> autocorrectionService.findById(s, autocorrectionId)
				.onItem()
				.ifNotNull()
				.transformToUni(autocorrection -> {
					bucket.setAutocorrection(autocorrection);
					return persist(s, bucket).map(t -> Tuple2.of(t, autocorrection));
				})
			)
		);
	}

	public Uni<Tuple2<Bucket, Language>> bindLanguage(long bucketId, long languageId) {
		return sessionFactory.withTransaction((s, tr) -> findById(s, bucketId)
			.onItem()
			.ifNotNull()
			.transformToUni(bucket -> languageService.findById(s, languageId)
				.onItem()
				.ifNotNull()
				.transformToUni(language -> s.fetch(bucket.getAvailableLanguages())
					.onItem()
					.ifNotNull()
					.transformToUni(availableLanguages -> {

						if (!containsLanguage(availableLanguages, languageId)) {
							return Uni.createFrom().<Tuple2<Bucket, Language>>failure(
								new ValidationException(DEFAULT_LANGUAGE_NOT_AVAILABLE));
						}

						bucket.setDefaultLanguage(language);
						return persist(s, bucket).map(t -> Tuple2.of(t, language));
					}))));
	}

	/**
	 * @deprecated Query Analysis, with Annotator and Rule, will be removed in
	 *             a future release. Use {@link #bindAutocomplete} for
	 *             autocompletion and {@link #bindAutocorrection} for spelling
	 *             correction.
	 */
	@Deprecated(forRemoval = true)
	public Uni<Tuple2<Bucket, QueryAnalysis>> bindQueryAnalysis(long bucketId, long queryAnalysisId) {
		return sessionFactory.withTransaction((s, tr) -> findById(s, bucketId)
			.onItem()
			.ifNotNull()
			.transformToUni(bucket -> queryAnalysisService.findById(s, queryAnalysisId)
				.onItem()
				.ifNotNull()
				.transformToUni(queryAnalysis -> {
					bucket.setQueryAnalysis(queryAnalysis);
					return persist(s, bucket).map(t -> Tuple2.of(t, queryAnalysis));
				})));
	}

	/**
	 * Binds a specific {@link RAGConfiguration} to a {@link Bucket}.
	 * If both exist, it associates the
	 * {@code RAGConfiguration} with the {@code Bucket} according to the
	 * {@link RAGType}.
	 * </p>
	 *
	 * @param bucketId The ID of the {@link Bucket} to bind the
	 * {@link RAGConfiguration} to.
	 * @param ragConfigurationId The ID of the {@link RAGConfiguration} to bind.
	 * @return A {@link Uni} emitting a {@link Tuple2} containing the persisted
	 * {@link Bucket} and the bound {@link RAGConfiguration}, or an empty
	 * {@link Uni} if either the {@link Bucket} or the
	 * {@link RAGConfiguration} is not found. The operation is performed
	 * within a transaction.
	 */
	public Uni<Tuple2<Bucket, RAGConfiguration>> bindRAGConfiguration(
		long bucketId, long ragConfigurationId) {

		return sessionFactory.withTransaction((s, tr) ->
			findById(s, bucketId)
				.onItem()
				.ifNotNull()
				.transformToUni(bucket ->
					ragConfigurationService.findById(s, ragConfigurationId)
						.onItem()
						.ifNotNull()
						.transformToUni(ragConfiguration -> {
							switch (ragConfiguration.getType()) {
								case CHAT_RAG -> bucket.setRagConfigurationChat(ragConfiguration);
								case CHAT_RAG_TOOL ->
									bucket.setRagConfigurationChatTool(ragConfiguration);
								case SIMPLE_GENERATE -> bucket.setRagConfigurationSimpleGenerate(ragConfiguration);
							}

							return persist(s, bucket)
								.map(bucketPersisted ->
									Tuple2.of(bucketPersisted, ragConfiguration)
								);
						})
				)
		);
	}

	public Uni<Tuple2<Bucket, SearchConfig>> bindSearchConfig(long bucketId, long searchConfigId) {
		return sessionFactory.withTransaction((s, tr) -> findById(s, bucketId)
			.onItem()
			.ifNotNull()
			.transformToUni(bucket -> searchConfigService.findById(s, searchConfigId)
				.onItem()
				.ifNotNull()
				.transformToUni(searchConfig -> {
					bucket.setSearchConfig(searchConfig);
					return persist(s, bucket).map(t -> Tuple2.of(t, searchConfig));
				})));
	}

	public Uni<Bucket> create(BucketDTO bucketDTO) {
		if ( bucketDTO instanceof BucketWithListsDTO bucketWithListsDTO) {

			if (!isDefaultLanguageAvailable(
				bucketWithListsDTO.getDefaultLanguageId(),
				bucketWithListsDTO.getLanguageIds())) {

				return Uni.createFrom().failure(
					new ValidationException(DEFAULT_LANGUAGE_NOT_AVAILABLE));
			}

			var transientBucket = mapper.create(bucketWithListsDTO);

			return sessionFactory.withTransaction(
				(s, transaction) -> super.create(s, transientBucket)
					.flatMap(bucket -> {

						//UniBuilder to prevent empty unis
						UniJoin.Builder<Void> builder = Uni.join().builder();
						builder.add(Uni.createFrom().voidItem());

						//Datasource
						var datasourceIds = bucketWithListsDTO.getDatasourceIds();

						if (datasourceIds != null && !datasourceIds.isEmpty()) {

							for (long datasourceId : datasourceIds) {

								builder.add(addDatasource(
									bucket.getId(), datasourceId)
									.replaceWithVoid()
								);

							}

						}

						//Suggestion Category
						var suggestionCategoryIds =
							bucketWithListsDTO.getSuggestionCategoryIds();


						if (suggestionCategoryIds != null && !suggestionCategoryIds.isEmpty()) {

							for (long suggestionCategoryId : suggestionCategoryIds) {

								builder.add(addSuggestionCategory(
										bucket.getId(), suggestionCategoryId
									).replaceWithVoid()
								);

							}


						}

						//Tab
						var tabIds = bucketWithListsDTO.getTabIds();

						if (tabIds != null && !tabIds.isEmpty()) {

							for (long tabId : tabIds) {

								builder.add(addTabToBucket(
									bucket.getId(), tabId)
									.replaceWithVoid()
								);
							}

						}

						//Language
						var languageIds = bucketWithListsDTO.getLanguageIds();

						if(languageIds != null && !languageIds.isEmpty()) {

							for(long languageId : languageIds) {

								builder.add(addLanguage(
									bucket.getId(), languageId)
									.replaceWithVoid()
								);
							}

						}

						//QueryAnalysis
						if (bucketWithListsDTO.getQueryAnalysisId() != null) {

							var queryAnalysis =
								s.getReference(QueryAnalysis.class, bucketWithListsDTO.getQueryAnalysisId());

							bucket.setQueryAnalysis(queryAnalysis);

						}

						//SearchConfig
						if (bucketWithListsDTO.getSearchConfigId() != null) {
							var searchConfig =
								s.getReference(SearchConfig.class, bucketWithListsDTO.getSearchConfigId());

							bucket.setSearchConfig(searchConfig);
						}

						//DefaultLanguage
						if (bucketWithListsDTO.getDefaultLanguageId() != null) {
							var defaultLanguage =
								s.getReference(Language.class, bucketWithListsDTO.getDefaultLanguageId());

							bucket.setDefaultLanguage(defaultLanguage);
						}

						//RAGConfigurations
						//RAGConfigurationChat
						if (bucketWithListsDTO.getRagConfigurationChat() != null) {
							var ragConfigurationChat =
								s.getReference(
									RAGConfiguration.class,
									bucketWithListsDTO.getRagConfigurationChat()
								);

							bucket.setRagConfigurationChat(ragConfigurationChat);
						}

						//RAGConfigurationChatTool
						if (bucketWithListsDTO.getRagConfigurationChatTool() != null) {
							var ragConfigurationChatTool =
								s.getReference(
									RAGConfiguration.class,
									bucketWithListsDTO.getRagConfigurationChatTool()
								);

							bucket.setRagConfigurationChatTool(ragConfigurationChatTool);
						}

						//RAGConfigurationSimpleGenerate
						if (bucketWithListsDTO.getRagConfigurationSimpleGenerate() != null) {
							var ragConfigurationSimpleGenerate =
								s.getReference(
									RAGConfiguration.class,
									bucketWithListsDTO.getRagConfigurationSimpleGenerate()
								);

							bucket.
								setRagConfigurationSimpleGenerate(ragConfigurationSimpleGenerate);
						}

						//Autocorrection
						if (bucketWithListsDTO.getAutocorrectionId() != null) {
							var autocorrection =
								s.getReference(
									Autocorrection.class,
									bucketWithListsDTO.getAutocorrectionId()
								);

							bucket.setAutocorrection(autocorrection);
						}

						//Autocomplete
						if (bucketWithListsDTO.getAutocompleteId() != null) {
							var autocomplete =
								s.getReference(
									Autocomplete.class,
									bucketWithListsDTO.getAutocompleteId()
								);

							bucket.setAutocomplete(autocomplete);
						}

						return builder.joinAll()
							.usingConcurrencyOf(1)
							.andCollectFailures()
							.onFailure()
							.invoke(throwable -> logger.error(throwable))
							.flatMap(__ -> s.merge(bucket));
					}));
		}

		return super.create(bucketDTO);
	}

	public Uni<Bucket> enableTenant(long id) {
		return sessionFactory.withTransaction((s, t) -> enableTenant(s, id));
	}

	public Uni<Bucket> enableTenant(Mutiny.Session s, long id) {
		return findById(s, id)
			.flatMap(bucket -> {

				if (bucket == null) {
					return Uni
						.createFrom()
						.failure(new NotFoundException("Bucket not found for id " + id));
				}

				TenantBinding bucketBinding = bucket.getTenantBinding();

				if (bucketBinding == null) {
					CriteriaBuilder criteriaBuilder = sessionFactory.getCriteriaBuilder();

					CriteriaQuery<TenantBinding> query =
						criteriaBuilder.createQuery(TenantBinding.class);

					query.from(TenantBinding.class);

					return s
						.createQuery(query)
						.getSingleResultOrNull()
						.flatMap(tb -> {

							if (tb == null) {
								return Uni
									.createFrom()
									.failure(new NotFoundException(
										"Tenant binding not found create one first"));
							}

							bucket.setTenantBinding(tb);
							tb.setBucket(bucket);

							return s
								.persist(tb)
								.map(t -> bucket)
								.call(s::flush);

						});

				}

				return Uni.createFrom().item(bucket);

			});
	}

	public Uni<List<Bucket>> findUnboundBucketsByDatasource(long datasourceId) {
		return sessionFactory.withTransaction(s -> {
			CriteriaBuilder cb = sessionFactory.getCriteriaBuilder();

			CriteriaQuery<Bucket> criteriaQuery = cb.createQuery(Bucket.class);
			Root<Bucket> bucketRoot = criteriaQuery.from(Bucket.class);

			criteriaQuery.select(bucketRoot);

			var idsToExcludeQuery = criteriaQuery.subquery(Long.class);
			Root<Bucket> bucketRootToExclude = idsToExcludeQuery.from(Bucket.class);

			Join<Bucket, Datasource> tabJoinToExclude =
				bucketRootToExclude.join(Bucket_.datasources, JoinType.INNER);

			idsToExcludeQuery
				.select(bucketRootToExclude.get(Bucket_.id))
				.where(cb.equal(tabJoinToExclude.get(Datasource_.id), datasourceId));

			criteriaQuery.where(
				cb.not(bucketRoot.get(Bucket_.id).in(idsToExcludeQuery)));

			return s.createQuery(criteriaQuery).getResultList();
		});
	}

	public Uni<List<Bucket>> findUnboundBucketsBySuggestionCategory(long suggestionCategoryId) {
		return sessionFactory.withTransaction(s -> {
			CriteriaBuilder cb = sessionFactory.getCriteriaBuilder();
			CriteriaQuery<Bucket> criteriaQuery = cb.createQuery(Bucket.class);

			// Root for Bucket entity
			Root<Bucket> bucketRoot = criteriaQuery.from(Bucket.class);

			// Subquery to find buckets already associated with the suggestion category
			Subquery<Long> subquery = criteriaQuery.subquery(Long.class);
			Root<SuggestionCategory> scRoot = subquery.from(SuggestionCategory.class);

			// Join SuggestionCategory to Bucket via bucket field in SuggestionCategory
			Join<SuggestionCategory, Bucket> joinBucket = scRoot.join(
				SuggestionCategory_.buckets,
				JoinType.INNER
			);

			// Apply the condition that the suggestion category id matches the provided id
			subquery.select(joinBucket.get(Bucket_.id))
				.where(cb.equal(scRoot.get(SuggestionCategory_.id), suggestionCategoryId));

			// Build the main query: select buckets where their id is not in the subquery result
			criteriaQuery.select(bucketRoot)
				.where(cb.not(bucketRoot.get(Bucket_.id).in(subquery)));

			return s.createQuery(criteriaQuery).getResultList();
		});
	}

	public Uni<List<Bucket>> findUnboundBucketsByTab(long tabId) {
		return sessionFactory.withTransaction(s -> {
			CriteriaBuilder cb = sessionFactory.getCriteriaBuilder();

			CriteriaQuery<Bucket> criteriaQuery = cb.createQuery(Bucket.class);
			Root<Bucket> bucketRoot = criteriaQuery.from(Bucket.class);

			criteriaQuery.select(bucketRoot);

			var idsToExcludeQuery = criteriaQuery.subquery(Long.class);
			Root<Bucket> bucketRootToExclude = idsToExcludeQuery.from(Bucket.class);

			Join<Bucket, Tab> tabJoinToExclude =
				bucketRootToExclude.join(Bucket_.tabs, JoinType.INNER);

			idsToExcludeQuery
				.select(bucketRootToExclude.get(Bucket_.id))
				.where(cb.equal(tabJoinToExclude.get(Tab_.id), tabId));

			criteriaQuery.where(
				cb.not(bucketRoot.get(Bucket_.id).in(idsToExcludeQuery)));

			return s.createQuery(criteriaQuery).getResultList();
		});
	}

	public Uni<Autocomplete> getAutocomplete(Long bucketId) {
		return sessionFactory.withTransaction(s -> findById(s, bucketId)
			.flatMap(bucket -> s.fetch(bucket.getAutocomplete())));
	}

	public Uni<Autocorrection> getAutocorrection(Long bucketId) {
		return sessionFactory.withTransaction(s -> findById(s, bucketId)
			.flatMap(bucket -> s.fetch(bucket.getAutocorrection())));
	}

	public Uni<Long> getCountIndexFromBucket(Long bucketId) {
		return consumeExistedIndexNames(
			bucketId, list ->
				Uni
					.createFrom()
					.item(
						list
							.stream()
							.filter(io.smallrye.mutiny.tuples.Tuple2::getItem1)
							.count()
					)
		);
	}

	public Uni<Bucket> getCurrentBucket() {
		return sessionFactory.withTransaction(session -> session
			.createNamedQuery(Bucket.CURRENT_NAMED_QUERY, Bucket.class)
			.getSingleResult()
		);
	}

	public Uni<Bucket> getCurrentBucket(String tenantId) {
		return sessionFactory.withTransaction(tenantId, (s, t) -> s
			.createNamedQuery(Bucket.CURRENT_NAMED_QUERY, Bucket.class)
			.getSingleResult()
		);
	}

	public Uni<Page<Datasource>> getDatasources(long bucketId, Pageable pageable, Filter filter) {
		return getDatasources(new Long[] {bucketId}, pageable, filter);
	}

	public Uni<Page<Datasource>> getDatasources(
		long bucketId, Pageable pageable, String searchText) {
		return getDatasources(new Long[] {bucketId}, pageable, searchText);
	}

	public Uni<Page<Datasource>> getDatasources(
		Long[] bucketIds, Pageable pageable, String searchText) {

		return findAllPaginatedJoin(
			bucketIds, Bucket_.DATASOURCES, Datasource.class,
			pageable.getLimit(), pageable.getSortBy().name(), pageable.getAfterId(),
			pageable.getBeforeId(), searchText);
	}

	public Uni<Page<Datasource>> getDatasources(
		Long[] bucketIds, Pageable pageable, Filter filter) {

		 return findAllPaginatedJoin(
			 bucketIds, Bucket_.DATASOURCES, Datasource.class,
			 pageable.getLimit(), pageable.getSortBy().name(), pageable.getAfterId(),
			 pageable.getBeforeId(), filter);
	}

	public Uni<Connection<Datasource>> getDatasourcesConnection(
		long bucketId, String after, String before, Integer first, Integer last,
		String searchText, Set<SortBy> sortByList, boolean notEqual) {

		return findJoinConnection(
			bucketId, Bucket_.DATASOURCES, Datasource.class,
			datasourceService.getSearchFields(), after, before, first, last,
			searchText, sortByList, notEqual);
	}

	public Uni<Long> getDocCountFromBucket(Long bucketId) {
		return consumeExistedIndexNames(
			bucketId, l -> consumeExistedIndexNames(indexService::indexCount, 0L, l));
	}

	@Override
	public Class<Bucket> getEntityClass() {
		return Bucket.class;
	}

	public Uni<Language> getLanguage(Bucket bucket) {
		return sessionFactory.withTransaction(
			s -> s.fetch(bucket.getDefaultLanguage()));
	}

	public Uni<Language> getLanguage(long bucketId) {
		return sessionFactory.withTransaction(s -> findById(s, bucketId)
			.flatMap(b -> s.fetch(b.getDefaultLanguage())));
	}

	public Uni<Page<Language>> getLanguages(long bucketId, Pageable pageable, Filter filter) {
		return getLanguages(new Long[] {bucketId}, pageable, filter);
	}

	public Uni<Page<Language>> getLanguages(
		long bucketId, Pageable pageable, String searchText) {
		return getLanguages(new Long[] {bucketId}, pageable, searchText);
	}

	public Uni<Page<Language>> getLanguages(
		Long[] bucketIds, Pageable pageable, String searchText) {

		return findAllPaginatedJoin(
			bucketIds, Bucket_.AVAILABLE_LANGUAGES, Language.class,
			pageable.getLimit(), pageable.getSortBy().name(), pageable.getAfterId(),
			pageable.getBeforeId(), searchText);
	}

	public Uni<Page<Language>> getLanguages(
		Long[] bucketIds, Pageable pageable, Filter filter) {

		return findAllPaginatedJoin(
			bucketIds, Bucket_.AVAILABLE_LANGUAGES, Language.class,
			pageable.getLimit(), pageable.getSortBy().name(), pageable.getAfterId(),
			pageable.getBeforeId(), filter);
	}

	public Uni<Connection<Language>> getLanguagesConnection(
		long bucketId, String after, String before, Integer first, Integer last,
		String searchText, Set<SortBy> sortByList, boolean notEqual) {

		return findJoinConnection(
			bucketId, Bucket_.AVAILABLE_LANGUAGES, Language.class,
			languageService.getSearchFields(), after, before, first, last,
			searchText, sortByList, notEqual);
	}

	/**
	 * @deprecated Query Analysis, with Annotator and Rule, will be removed in
	 *             a future release. Use {@link #getAutocomplete} for
	 *             autocompletion and {@link #getAutocorrection} for spelling
	 *             correction.
	 */
	@Deprecated(forRemoval = true)
	public Uni<QueryAnalysis> getQueryAnalysis(long bucketId) {
		return sessionFactory.withTransaction(s -> findById(s, bucketId)
			.flatMap(bucket -> s.fetch(bucket.getQueryAnalysis())));
	}

	public Uni<RAGConfiguration> getRagConfigurationChat(long bucketId) {
		return sessionFactory.withTransaction(s -> findById(s, bucketId)
			.flatMap(bucket -> s.fetch(bucket.getRagConfigurationChat())));
	}

	public Uni<RAGConfiguration> getRagConfigurationChatTool(long bucketId) {
		return sessionFactory.withTransaction(s -> findById(s, bucketId)
			.flatMap(bucket -> s.fetch(bucket.getRagConfigurationChatTool())));
	}

	public Uni<RAGConfiguration> getRagConfigurationSimpleGenerate(long bucketId) {
		return sessionFactory.withTransaction(s -> findById(s, bucketId)
			.flatMap(bucket -> s.fetch(bucket.getRagConfigurationSimpleGenerate())));
	}

	public Uni<SearchConfig> getSearchConfig(long bucketId) {
		return sessionFactory.withTransaction(s -> findById(s, bucketId)
			.flatMap(bucket -> s.fetch(bucket.getSearchConfig())));
	}

	@Override
	public String[] getSearchFields() {
		return new String[] {Bucket_.NAME, Bucket_.DESCRIPTION};
	}

	public Uni<Connection<Sorting>> getSortings(
		Long id, String after, String before, Integer first, Integer last,
		String searchText, Set<SortBy> sortByList, boolean notEqual) {

		return findJoinConnection(
			id, Bucket_.SORTINGS, Sorting.class,
			sortingService.getSearchFields(), after, before, first,
			last, searchText, sortByList, notEqual);
	}

	public Uni<Set<SuggestionCategory>> getSuggestionCategories(long bucketId) {
		return sessionFactory.withTransaction(s -> findById(s, bucketId)
			.flatMap(bucket -> s.fetch(bucket.getSuggestionCategories())));

	}

	public Uni<Page<SuggestionCategory>> getSuggestionCategories(
		long bucketId, Pageable pageable, String searchText) {

		return findAllPaginatedJoin(
			new Long[]{bucketId}, Bucket_.SUGGESTION_CATEGORIES, SuggestionCategory.class,
			pageable.getLimit(), pageable.getSortBy().name(), pageable.getAfterId(),
			pageable.getBeforeId(), searchText);
	}

	public Uni<Page<SuggestionCategory>> getSuggestionCategories(
		long bucketId, Pageable pageable, Filter filter) {

		return findAllPaginatedJoin(
			new Long[]{bucketId}, Bucket_.SUGGESTION_CATEGORIES, SuggestionCategory.class,
			pageable.getLimit(), pageable.getSortBy().name(), pageable.getAfterId(),
			pageable.getBeforeId(), filter);
	}

	public Uni<Connection<SuggestionCategory>> getSuggestionCategoriesConnection(
		Long id, String after, String before, Integer first, Integer last,
		String searchText, Set<SortBy> sortByList, boolean notEqual) {
		return findJoinConnection(
			id, Bucket_.SUGGESTION_CATEGORIES, SuggestionCategory.class,
			suggestionCategoryService.getSearchFields(), after, before, first,
			last, searchText, sortByList, notEqual);
	}

	public Uni<Connection<Tab>> getTabs(
		Long id, String after, String before, Integer first, Integer last,
		String searchText, Set<SortBy> sortByList, boolean notEqual) {

		return findJoinConnection(
			id, Bucket_.TABS, Tab.class,
			tabService.getSearchFields(), after, before, first,
			last, searchText, sortByList, notEqual);
	}

	public Uni<List<CatResponse>> get_catIndices(Long bucketId){
		return consumeExistedIndexNames(
			bucketId, l -> consumeExistedIndexNames(indexService::get_catIndices, List.of(), l));
	}

	public Uni<List<TabResponseDTO>> getTabList(String virtualhost, boolean translated) {
		return sessionFactory.withTransaction(session -> {

			CriteriaBuilder cb = sessionFactory.getCriteriaBuilder();

			CriteriaQuery<Tab> query = cb.createQuery(Tab.class);

			Root<Bucket> from = query.from(Bucket.class);

			Join<Bucket, TenantBinding> tenantBindingJoin =
				from.join(Bucket_.tenantBinding);

			Join<Bucket, Tab> tabsJoin = from.join(Bucket_.tabs);

			Fetch<Tab, TokenTab> tokenTabFetch = tabsJoin.fetch(Tab_.tokenTabs, JoinType.LEFT);

			tokenTabFetch.fetch(TokenTab_.docTypeField, JoinType.LEFT);

			Fetch<Tab, Sorting> sortingFetch = tabsJoin.fetch(Tab_.sortings, JoinType.LEFT);

			sortingFetch.fetch(Sorting_.docTypeField, JoinType.LEFT);

			query.select(tabsJoin);

			query.where(
				cb.equal(
					tenantBindingJoin.get(TenantBinding_.virtualHost),
					virtualhost
				)
			);

			query.orderBy(cb.desc(tabsJoin.get(Tab_.priority)));


			return session
				.createQuery(query)
				.getResultList()
				.chain(tabs -> {
					if (translated) {
						var sortings = tabs.stream()
							.map(Tab::getSortings)
							.flatMap(Collection::stream)
							.map(K9Entity::getId)
							.distinct()
							.toList();


						return translationService
							.getTranslationMaps(
								Tab.class,
								tabs.stream()
									.map(K9Entity::getId)
									.toList())
							.flatMap(tabTranslationMaps -> translationService.getTranslationMaps(
										Sorting.class,
										sortings
									)
									.map(sortingsTranslationMaps -> bucketResourceMapper.toTabResponseDtoList(
										tabs,
										tabTranslationMaps,
										sortingsTranslationMaps
									))
							);
					}
					else {
						return Uni
							.createFrom()
							.item(bucketResourceMapper.toTabResponseDtoList(tabs));
					}
				});
		});

	}

	public Uni<Bucket> patch(long bucketId, BucketDTO bucketDTO) {
		if ( bucketDTO instanceof BucketWithListsDTO bucketWithListsDTO ) {

			return sessionFactory.withTransaction(
				(s, transaction) -> findById(s, bucketId)
					.call(bucket -> Mutiny.fetch(bucket.getDatasources()))
					.call(bucket -> Mutiny.fetch(bucket.getSuggestionCategories()))
					.call(bucket -> Mutiny.fetch(bucket.getTabs()))
					.call(bucket -> Mutiny.fetch(bucket.getAvailableLanguages()))
					.flatMap(bucket -> {
						var newStateBucket = mapper.patch(bucket, bucketWithListsDTO);

						//UniBuilder to prevent empty unis
						UniJoin.Builder<Void> builder = Uni.join().builder();
						builder.add(Uni.createFrom().voidItem());

						//Datasource
						var datasourceIds = bucketWithListsDTO.getDatasourceIds();

						if (datasourceIds != null) {

							//Iterate over the old datasources to remove the bucket from their list of buckets
							var oldDatasources = newStateBucket.getDatasources();

							for (Datasource oldDatasource : oldDatasources) {
								builder.add(removeDatasource(
									bucketId, oldDatasource.getId())
									.replaceWithVoid());
							}

							for (long datasourceId : datasourceIds) {

								builder.add(addDatasource(
									bucketId, datasourceId)
									.replaceWithVoid());
							}

						}

						//Suggestion Category
						var suggestionCategoryIds =
							bucketWithListsDTO.getSuggestionCategoryIds();

						if (suggestionCategoryIds != null) {

							//Iterate over the old suggestionCategory to remove the bucket associated with them
							var oldSuggestionCategories =
								newStateBucket.getSuggestionCategories();

							for (SuggestionCategory oldSuggestionCategory : oldSuggestionCategories) {

								builder.add(removeSuggestionCategory(
									bucketId, oldSuggestionCategory.getId())
									.replaceWithVoid()
								);

							}

							for (long suggestionCategoryId : suggestionCategoryIds) {

								builder.add(addSuggestionCategory(
									bucketId, suggestionCategoryId)
									.replaceWithVoid()
								);
							}


						}

						//Tab
						var tabIds = bucketWithListsDTO.getTabIds();

						if (tabIds != null) {
							var oldTabs = bucket.getTabs();

							for (Tab oldTab : oldTabs) {
								builder.add(removeTabFromBucket(
									bucketId, oldTab.getId())
									.replaceWithVoid()
								);
							}

							for (long tabId : tabIds) {

								builder.add(addTabToBucket(
									bucketId, tabId)
									.replaceWithVoid()
								);

							}

						}

						//Language
						var languageIds = bucketWithListsDTO.getLanguageIds();

						if (languageIds != null) {
							var oldLanguages = bucket.getAvailableLanguages();

							for (Language oldLanguage : oldLanguages) {

								//Removing a language that stays would clear it as default language
								if (!languageIds.contains(oldLanguage.getId())) {
									builder.add(removeLanguage(
										bucketId, oldLanguage.getId())
										.replaceWithVoid()
									);
								}
							}

							for (long languageId : languageIds) {

								builder.add(addLanguage(
									bucketId, languageId)
									.replaceWithVoid()
								);

							}

						}

						//QueryAnalysis
						if (bucketWithListsDTO.getQueryAnalysisId() != null) {
							var queryAnalysis =
								s.getReference(QueryAnalysis.class, bucketWithListsDTO.getQueryAnalysisId());

							bucket.setQueryAnalysis(queryAnalysis);
							builder.add(s.persist(bucket));
						}

						//SearchConfig
						if (bucketWithListsDTO.getSearchConfigId() != null) {
							var searchConfig =
								s.getReference(SearchConfig.class, bucketWithListsDTO.getSearchConfigId());

							bucket.setSearchConfig(searchConfig);
							builder.add(s.persist(bucket));
						}

						//DefaultLanguage
						var defaultLanguageId = bucketWithListsDTO.getDefaultLanguageId();

						if (defaultLanguageId != null) {

							//A patch keeps the languages already associated when languageIds is unset
							var availableLanguageIds = languageIds != null
								? languageIds
								: bucket.getAvailableLanguages().stream()
									.map(Language::getId)
									.collect(Collectors.toSet());

							if (!isDefaultLanguageAvailable(
								defaultLanguageId, availableLanguageIds)) {

								return Uni.createFrom().<Bucket>failure(
									new ValidationException(DEFAULT_LANGUAGE_NOT_AVAILABLE));
							}

							//Applied once the language associations have been reconciled, so that
							//removeLanguage cannot clear the default language set here
							builder.add(Uni.createFrom().<Void>deferred(() -> {
								bucket.setDefaultLanguage(
									s.getReference(Language.class, defaultLanguageId));

								return s.persist(bucket);
							}));
						}

						//RAGConfigurations
						//RAGConfigurationChat
						if (bucketWithListsDTO.getRagConfigurationChat() != null) {
							var ragConfigurationChat = s.getReference(
								RAGConfiguration.class,
								bucketWithListsDTO.getRagConfigurationChat()
							);

							bucket.setRagConfigurationChat(ragConfigurationChat);
							builder.add(s.persist(bucket));
						}

						//RAGConfigurationChatTool
						if (bucketWithListsDTO.getRagConfigurationChatTool() != null) {
							var ragConfigurationChatTool = s.getReference(
								RAGConfiguration.class,
								bucketWithListsDTO.getRagConfigurationChatTool()
							);

							bucket.setRagConfigurationChatTool(ragConfigurationChatTool);
							builder.add(s.persist(bucket));
						}

						//RAGConfigurationSimpleGenerate
						if (bucketWithListsDTO.getRagConfigurationSimpleGenerate() != null) {
							var ragConfigurationSimpleGenerate = s.getReference(
								RAGConfiguration.class,
								bucketWithListsDTO.getRagConfigurationSimpleGenerate()
							);

							bucket.
								setRagConfigurationSimpleGenerate(ragConfigurationSimpleGenerate);
							builder.add(s.persist(bucket));
						}

						//Autocorrection
						if (bucketWithListsDTO.getAutocorrectionId() != null) {
							var autocorrection =
								s.getReference(
									Autocorrection.class,
									bucketWithListsDTO.getAutocorrectionId()
								);

							bucket.setAutocorrection(autocorrection);
							builder.add(s.persist(bucket));
						}

						//Autocomplete
						if (bucketWithListsDTO.getAutocompleteId() != null) {
							var autocomplete =
								s.getReference(
									Autocomplete.class,
									bucketWithListsDTO.getAutocompleteId()
								);

							bucket.setAutocomplete(autocomplete);
							builder.add(s.persist(bucket));
						}

						return builder.joinAll()
							.usingConcurrencyOf(1)
							.andCollectFailures()
							.onFailure()
							.invoke(throwable -> logger.error(throwable))
							.flatMap(__ -> s.merge(newStateBucket));
					})
			);
		}

		return super.patch(bucketId, bucketDTO);
	}

	public Uni<Tuple2<Bucket, Datasource>> removeDatasource(long bucketId, long datasourceId) {
		return sessionFactory.withTransaction((s, tr) -> findById(s, bucketId)
			.onItem()
			.ifNotNull()
			.transformToUni(bucket -> datasourceService.findById(s, datasourceId)
				.onItem()
				.ifNotNull()
				.transformToUni(datasource -> s.fetch(datasource.getBuckets()).flatMap(buckets -> {
					if (buckets.remove(bucket)) {
						datasource.setBuckets(buckets);
						return persist(s, datasource).map((newD) -> Tuple2.of(bucket, newD));
					}
					return Uni.createFrom().nullItem();
				}))));
	}

	public Uni<Tuple2<Bucket, Language>> removeLanguage(long bucketId, long languageId) {
		return sessionFactory.withTransaction((s, tr) -> findById(s, bucketId)
			.onItem()
			.ifNotNull()
			.transformToUni(bucket -> s.fetch(bucket.getAvailableLanguages())
				.onItem()
				.ifNotNull()
				.transformToUni(languages -> {

					if (bucket.removeLanguage(
						languages, languageId)) {

						//A language that is no longer available cannot stay the default one
						var defaultLanguage = bucket.getDefaultLanguage();

						if (defaultLanguage != null
							&& Objects.equals(defaultLanguage.getId(), languageId)) {

							bucket.setDefaultLanguage(null);
						}

						return persist(s, bucket)
							.map(newSC -> Tuple2.of(newSC, null));
					}

					return Uni.createFrom().nullItem();

				})));
	}

	public Uni<Tuple2<Bucket, Sorting>> removeSortingFromBucket(long id, long sortingId) {
		return sessionFactory.withTransaction((s, tr) -> findById(s, id)
			.onItem()
			.ifNotNull()
			.transformToUni(bucket -> s.fetch(bucket.getSortings())
				.onItem()
				.ifNotNull()
				.transformToUni(sortings -> {

					if (bucket.removeSorting(sortings, sortingId)) {

						return persist(s, bucket)
							.map(newSC -> Tuple2.of(newSC, null));
					}

					return Uni.createFrom().nullItem();

				})));
	}

	public Uni<Tuple2<Bucket, SuggestionCategory>> removeSuggestionCategory(long bucketId, long suggestionCategoryId) {
		return sessionFactory.withTransaction((s, tr) -> findById(s, bucketId)
			.onItem()
			.ifNotNull()
			.transformToUni(bucket -> s.fetch(bucket.getSuggestionCategories())
				.onItem()
				.ifNotNull()
				.transformToUni(suggestionCategories -> {

					if (bucket.removeSuggestionCategory(
						suggestionCategories, suggestionCategoryId)) {

						return persist(s, bucket)
							.map(newSC -> Tuple2.of(newSC, null));
					}

					return Uni.createFrom().nullItem();

				})));
	}

	public Uni<Tuple2<Bucket, Tab>> removeTabFromBucket(long id, long tabId) {
		return sessionFactory.withTransaction((s, tr) -> findById(s, id)
			.onItem()
			.ifNotNull()
			.transformToUni(bucket -> s.fetch(bucket.getTabs())
				.onItem()
				.ifNotNull()
				.transformToUni(tabs -> {

					if (bucket.removeTab(tabs, tabId)) {

						return persist(s, bucket)
							.map(newSC -> Tuple2.of(newSC, null));
					}

					return Uni.createFrom().nullItem();

				})));
	}

	public Uni<Tuple2<Bucket, Autocomplete>> unbindAutocomplete(long bucketId) {
		return sessionFactory.withTransaction(s -> findById(s, bucketId)
			.onItem()
			.ifNotNull()
			.transformToUni(bucket -> {
				bucket.setAutocomplete(null);
				return persist(s, bucket).map(t -> Tuple2.of(t, null));
			})
		);
	}

	public Uni<Tuple2<Bucket, Autocorrection>> unbindAutocorrection(long bucketId) {
		return sessionFactory.withTransaction(s -> findById(s, bucketId)
			.onItem()
			.ifNotNull()
			.transformToUni(bucket -> {
				bucket.setAutocorrection(null);
				return persist(s, bucket).map(t -> Tuple2.of(t, null));
			})
		);
	}

	public Uni<Tuple2<Bucket, Language>> unbindLanguage(long bucketId) {
		return sessionFactory.withTransaction((s, tr) -> findById(s, bucketId)
			.onItem()
			.ifNotNull()
			.transformToUni(bucket -> {
				bucket.setDefaultLanguage(null);
				return persist(s, bucket).map(t -> Tuple2.of(t, null));
			}));
	}

	/**
	 * @deprecated Query Analysis, with Annotator and Rule, will be removed in
	 *             a future release. Use {@link #unbindAutocomplete} for
	 *             autocompletion and {@link #unbindAutocorrection} for
	 *             spelling correction.
	 */
	@Deprecated(forRemoval = true)
	public Uni<Tuple2<Bucket, QueryAnalysis>> unbindQueryAnalysis(long bucketId) {
		return sessionFactory.withTransaction((s, tr) -> findById(s, bucketId)
			.onItem()
			.ifNotNull()
			.transformToUni(bucket -> {
				bucket.setQueryAnalysis(null);
				return persist(s, bucket).map(t -> Tuple2.of(t, null));
			}));
	}

	/**
	 * Unbinds a specific type of {@link RAGConfiguration} from a {@link Bucket}.
	 * If found, it sets the corresponding {@link RAGConfiguration} field
	 * (based on the provided{@link RAGType}) to {@code null}. The updated
	 * {@link Bucket} is then persisted.
	 * </p>
	 *
	 * @param bucketId The ID of the {@link Bucket} to unbind the
	 * {@link RAGConfiguration} from.
	 * @param ragType  The {@link RAGType} indicating which
	 * {@link RAGConfiguration} to unbind (e.g., CHAT, CHAT_TOOL,
	 * SEARCH).
	 * @return A {@link Uni} emitting a {@link Tuple2} containing the persisted
	 * {@link Bucket} with the specified {@link RAGConfiguration} unbound
	 * (set to {@code null}), or an empty {@link Uni} if the {@link Bucket}
	 * is not found. The operation is performed within a transaction. The
	 * second element of the {@link Tuple2} will always be {@code null} as the
	 * {@link RAGConfiguration} is being unbound.
	 */
	public Uni<Tuple2<Bucket, RAGConfiguration>> unbindRAGConfiguration(
		long bucketId, RAGType ragType) {

		return sessionFactory.withTransaction((s, tr) ->
			findById(s, bucketId)
				.onItem()
				.ifNotNull()
				.transformToUni(bucket -> {
					switch (ragType) {
						case CHAT_RAG -> bucket.setRagConfigurationChat(null);
						case CHAT_RAG_TOOL -> bucket.setRagConfigurationChatTool(null);
						case SIMPLE_GENERATE -> bucket.setRagConfigurationSimpleGenerate(null);
					}

					return persist(s, bucket)
						.map(bucketUpdated -> Tuple2.of(bucketUpdated, null));
				})
		);
	}

	public Uni<Tuple2<Bucket, SearchConfig>> unbindSearchConfig(long bucketId) {
		return sessionFactory.withTransaction((s, tr) -> findById(s, bucketId)
			.onItem()
			.ifNotNull()
			.transformToUni(bucket -> {
				bucket.setSearchConfig(null);
				return persist(s, bucket).map(t -> Tuple2.of(t, null));
			}));
	}

	public Uni<Bucket> update(long bucketId, BucketDTO bucketDTO) {
		if ( bucketDTO instanceof BucketWithListsDTO bucketWithListsDTO ) {

			return sessionFactory.withTransaction(
				(s, transaction) -> findById(s, bucketId)
					.call(bucket -> Mutiny.fetch(bucket.getDatasources()))
					.call(bucket -> Mutiny.fetch(bucket.getSuggestionCategories()))
					.call(bucket -> Mutiny.fetch(bucket.getTabs()))
					.call(bucket -> Mutiny.fetch(bucket.getAvailableLanguages()))
					.flatMap(bucket -> {
						var newStateBucket = mapper.update(bucket, bucketWithListsDTO);

						//UniBuilder to prevent empty unis
						UniJoin.Builder<Void> builder = Uni.join().builder();

						//Datasource
						var datasourceIds = bucketWithListsDTO.getDatasourceIds();

						//Iterate over the old datasources to remove the bucket from their list of buckets
						var oldDatasources = newStateBucket.getDatasources();

						for (Datasource oldDatasource : oldDatasources) {
							builder.add(removeDatasource(
								bucketId, oldDatasource.getId())
								.replaceWithVoid());
						}

						if (datasourceIds != null) {
							for (long datasourceId : datasourceIds) {

								builder.add(addDatasource(
									bucketId, datasourceId)
									.replaceWithVoid());
							}
						}

						//Suggestion Category
						var suggestionCategoryIds =
							bucketWithListsDTO.getSuggestionCategoryIds();

						//Iterate over the old suggestionCategory to remove the bucket associated with them
						var oldSuggestionCategories =
							newStateBucket.getSuggestionCategories();

						for (SuggestionCategory oldSuggestionCategory : oldSuggestionCategories) {

							builder.add(removeSuggestionCategory(
								bucketId, oldSuggestionCategory.getId())
								.replaceWithVoid()
							);

						}

						if (suggestionCategoryIds != null) {
							for (long suggestionCategoryId : suggestionCategoryIds) {

								builder.add(addSuggestionCategory(
									bucketId, suggestionCategoryId)
									.replaceWithVoid()
								);
							}
						}

						//Tab
						var tabIds = bucketWithListsDTO.getTabIds();

						var oldTabs = bucket.getTabs();

						for (Tab oldTab : oldTabs) {
							builder.add(removeTabFromBucket(
								bucketId, oldTab.getId())
								.replaceWithVoid()
							);
						}

						if (tabIds != null) {
							for (long tabId : tabIds) {

								builder.add(addTabToBucket(
									bucketId, tabId)
									.replaceWithVoid()
								);

							}
						}
						
						//Language
						var languageIds = bucketWithListsDTO.getLanguageIds();

						var oldLanguages = bucket.getAvailableLanguages();

						for (Language oldLanguage : oldLanguages) {
							builder.add(removeLanguage(
								bucketId, oldLanguage.getId())
								.replaceWithVoid()
							);
						}

						if (languageIds != null) {
							for (long languageId : languageIds) {

								builder.add(addLanguage(
									bucketId, languageId)
									.replaceWithVoid()
								);

							}
						}

						//QueryAnalysis
						QueryAnalysis queryAnalysis = null;

						if (bucketWithListsDTO.getQueryAnalysisId() != null) {
							queryAnalysis =
								s.getReference(QueryAnalysis.class, bucketWithListsDTO.getQueryAnalysisId());
						}

						bucket.setQueryAnalysis(queryAnalysis);

						//SearchConfig
						SearchConfig searchConfig = null;

						if (bucketWithListsDTO.getSearchConfigId() != null) {
							searchConfig =
								s.getReference(SearchConfig.class, bucketWithListsDTO.getSearchConfigId());
						}

						bucket.setSearchConfig(searchConfig);

						//DefaultLanguage
						var defaultLanguageId = bucketWithListsDTO.getDefaultLanguageId();

						if (!isDefaultLanguageAvailable(defaultLanguageId, languageIds)) {
							return Uni.createFrom().<Bucket>failure(
								new ValidationException(DEFAULT_LANGUAGE_NOT_AVAILABLE));
						}

						//Applied once the language associations have been reconciled, so that
						//removeLanguage cannot clear the default language set here
						builder.add(Uni.createFrom().<Void>deferred(() -> {
							bucket.setDefaultLanguage(defaultLanguageId != null
								? s.getReference(Language.class, defaultLanguageId)
								: null);

							return s.persist(bucket);
						}));

						//RAGConfigurations
						//RAGConfigurationChat
						RAGConfiguration ragConfigurationChat = null;

						if (bucketWithListsDTO.getRagConfigurationChat() != null) {
							ragConfigurationChat =
								s.getReference(
									RAGConfiguration.class,
									bucketWithListsDTO.getRagConfigurationChat()
								);
						}

						bucket.setRagConfigurationChat(ragConfigurationChat);

						//RAGConfigurationChatTool
						RAGConfiguration ragConfigurationChatTool = null;

						if (bucketWithListsDTO.getRagConfigurationChatTool() != null) {
							ragConfigurationChatTool =
								s.getReference(
									RAGConfiguration.class,
									bucketWithListsDTO.getRagConfigurationChatTool()
								);
						}

						bucket.setRagConfigurationChatTool(ragConfigurationChatTool);

						//RAGConfigurationSimpleGenerate
						RAGConfiguration ragConfigurationSimpleGenerate = null;

						if (bucketWithListsDTO.getRagConfigurationSimpleGenerate() != null) {
							ragConfigurationSimpleGenerate =
								s.getReference(
									RAGConfiguration.class,
									bucketWithListsDTO.getRagConfigurationSimpleGenerate()
								);
						}

						bucket.setRagConfigurationSimpleGenerate(ragConfigurationSimpleGenerate);

						//Autocorrection
						Autocorrection autocorrection = null;

						if (bucketWithListsDTO.getAutocorrectionId() != null) {
							autocorrection =
								s.getReference(
									Autocorrection.class,
									bucketWithListsDTO.getAutocorrectionId()
								);
						}

						bucket.setAutocorrection(autocorrection);

						//Autocomplete
						Autocomplete autocomplete = null;

						if (bucketWithListsDTO.getAutocompleteId() != null) {
							autocomplete =
								s.getReference(
									Autocomplete.class,
									bucketWithListsDTO.getAutocompleteId()
								);
						}

						bucket.setAutocomplete(autocomplete);

						builder.add(s.persist(bucket));

						return builder.joinAll()
							.usingConcurrencyOf(1)
							.andCollectFailures()
							.onFailure()
							.invoke(throwable -> logger.error(throwable))
							.flatMap(__ -> s.merge(newStateBucket));
					})
			);
		}

		return super.update(bucketId, bucketDTO);
	}

	private <T> Uni<T> consumeExistedIndexNames(
		Long bucketId,
		Function<
			List<io.smallrye.mutiny.tuples.Tuple2<Boolean, String>>,
			Uni<? extends T>> mapper) {

		return sessionFactory.withTransaction(s -> getDataIndexNames(bucketId, s))
			.flatMap(indexService::getExistsAndIndexNames)
			.flatMap(mapper);

	}

	private Uni<List<String>> getDataIndexNames(Long bucketId, Mutiny.Session s) {

		CriteriaBuilder cb = sessionFactory.getCriteriaBuilder();
		CriteriaQuery<String> criteriaQuery = cb.createQuery(String.class);

		Root<Bucket> bucketRoot = criteriaQuery.from(Bucket.class);

		Join<Bucket, Datasource> datasourceJoin = bucketRoot.join(Bucket_.datasources);

		Join<Datasource, DataIndex> dataIndexJoin =
			datasourceJoin.join(Datasource_.dataIndex);

		criteriaQuery.select(dataIndexJoin.get(DataIndex_.name));
		criteriaQuery.where(cb.equal(bucketRoot.get(Bucket_.id), bucketId));

		criteriaQuery.distinct(true);

		return s.createQuery(criteriaQuery).getResultList();
	}

}
