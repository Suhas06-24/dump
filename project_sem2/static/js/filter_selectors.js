(function () {
    function toArray(nodeList) {
        return Array.prototype.slice.call(nodeList || []);
    }

    function setSelectOptions(select, values, selectedValue, emptyLabel, preserveEmptySelection) {
        if (!select) {
            return "";
        }

        const normalized = values || [];
        const hasSelected = normalized.includes(selectedValue);
        const keepEmpty = Boolean(preserveEmptySelection && typeof emptyLabel === "string");
        const resolvedValue = hasSelected
            ? selectedValue
            : (keepEmpty ? "" : (normalized[0] || ""));

        select.innerHTML = "";

        if (typeof emptyLabel === "string") {
            const option = document.createElement("option");
            option.value = "";
            option.textContent = emptyLabel;
            option.selected = resolvedValue === "";
            select.appendChild(option);
        }

        normalized.forEach((value) => {
            const option = document.createElement("option");
            option.value = value;
            option.textContent = value;
            if (value === resolvedValue) {
                option.selected = true;
            }
            select.appendChild(option);
        });

        if (!resolvedValue && emptyLabel) {
            select.value = "";
        }

        return select.value || resolvedValue;
    }

    async function fetchOptions(url, state, city, electionType) {
        const params = new URLSearchParams();
        if (state) {
            params.set("state", state);
        }
        if (city) {
            params.set("city", city);
        }
        if (electionType) {
            params.set("election_type", electionType);
        }

        const response = await fetch(url + "?" + params.toString(), { cache: "no-store" });
        if (!response.ok) {
            throw new Error("Failed to load dependent options");
        }
        return response.json();
    }

    function wireDynamicForm(form) {
        const optionsUrl = form.dataset.optionsUrl;
        if (!optionsUrl) {
            return;
        }

        const mode = form.dataset.dynamicAreaForm || "";
        const autoSubmit = form.dataset.autoSubmit === "true";

        const stateSelect = form.querySelector('select[name="state"]');
        const citySelect = form.querySelector('select[name="city"]');
        const electionTypeSelect = form.querySelector('select[name="election_type"]');
        const constituencySelect = form.querySelector('select[name="constituency"]');

        if (!stateSelect || !citySelect || !constituencySelect) {
            return;
        }

        let isUpdating = false;

        async function refreshOptions(triggerSubmit) {
            if (isUpdating) {
                return;
            }

            isUpdating = true;
            try {
                const payload = await fetchOptions(
                    optionsUrl,
                    stateSelect.value,
                    citySelect.value,
                    electionTypeSelect ? electionTypeSelect.value : ""
                );

                const stateValue = setSelectOptions(stateSelect, payload.states || [], stateSelect.value);
                const cityValue = setSelectOptions(citySelect, payload.cities || [], citySelect.value);

                let electionTypeValue = "";
                if (electionTypeSelect) {
                    electionTypeValue = setSelectOptions(
                        electionTypeSelect,
                        payload.election_types || [],
                        electionTypeSelect.value
                    );
                }

                const constituencySource = electionTypeSelect
                    ? (payload.constituencies || [])
                    : (payload.all_constituencies || []);

                const emptyLabel = mode === "admin" ? "All in selected type" : null;
                setSelectOptions(
                    constituencySelect,
                    constituencySource,
                    constituencySelect.value,
                    emptyLabel,
                    mode === "admin"
                );

                if (autoSubmit && triggerSubmit) {
                    // Keep the latest values after cascading updates.
                    stateSelect.value = stateValue;
                    citySelect.value = cityValue;
                    if (electionTypeSelect) {
                        electionTypeSelect.value = electionTypeValue;
                    }
                    form.submit();
                }
            } catch (_error) {
                // Keep current values if API call fails.
            } finally {
                isUpdating = false;
            }
        }

        toArray(form.querySelectorAll("select")).forEach((select) => {
            select.addEventListener("change", function () {
                refreshOptions(true);
            });
        });

        refreshOptions(false);
    }

    const forms = document.querySelectorAll("form[data-dynamic-area-form]");
    toArray(forms).forEach(wireDynamicForm);
})();

