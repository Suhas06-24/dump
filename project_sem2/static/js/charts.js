(function () {
    const dashboardDataElement = document.getElementById("dashboard-initial-data");
    if (!dashboardDataElement) {
        return;
    }

    const liveUrl = document.documentElement.getAttribute("data-live-url");
    const candidateTableBody = document.getElementById("candidateResultsBody");

    const totalVotesAllEl = document.getElementById("totalVotesAll");
    const totalVotesScopeEl = document.getElementById("totalVotesScope");
    const totalVotersEl = document.getElementById("totalVoters");

    const candidateChartCtx = document.getElementById("candidateChart");
    const partyChartCtx = document.getElementById("partyChart");
    const constituencyChartCtx = document.getElementById("constituencyChart");

    let candidateChart = null;
    let partyChart = null;
    let constituencyChart = null;

    function upsertChart(existingChart, ctx, chartType, labels, values, colors) {
        if (!ctx) {
            return existingChart;
        }

        if (existingChart) {
            existingChart.data.labels = labels;
            existingChart.data.datasets[0].data = values;
            if (colors) {
                existingChart.data.datasets[0].backgroundColor = colors;
            }
            existingChart.update();
            return existingChart;
        }

        return new Chart(ctx, {
            type: chartType,
            data: {
                labels: labels,
                datasets: [
                    {
                        data: values,
                        backgroundColor: colors || "rgba(10, 61, 98, 0.8)",
                        borderColor: chartType === "bar" ? "rgba(10, 61, 98, 1)" : undefined,
                        borderWidth: chartType === "bar" ? 1 : 0,
                    },
                ],
            },
            options: {
                responsive: true,
                maintainAspectRatio: false,
                scales: chartType === "bar" ? { y: { beginAtZero: true, ticks: { precision: 0 } } } : undefined,
                plugins: {
                    legend: { display: chartType !== "bar" },
                },
            },
        });
    }

    function renderCandidateTable(rows) {
        if (!candidateTableBody) {
            return;
        }
        candidateTableBody.innerHTML = "";
        rows.forEach((row) => {
            const tr = document.createElement("tr");
            const values = [
                row.candidate_name,
                row.party_name,
                row.constituency,
                row.post,
                row.vote_count,
            ];
            values.forEach((value) => {
                const td = document.createElement("td");
                td.textContent = String(value ?? "");
                tr.appendChild(td);
            });
            candidateTableBody.appendChild(tr);
        });
    }

    function renderDashboard(data) {
        if (totalVotesAllEl) {
            totalVotesAllEl.textContent = data.totals.total_votes_all;
        }
        if (totalVotesScopeEl) {
            totalVotesScopeEl.textContent = data.totals.total_votes_scope;
        }
        if (totalVotersEl) {
            totalVotersEl.textContent = data.totals.total_voters;
        }

        renderCandidateTable(data.candidate_rows || []);

        candidateChart = upsertChart(
            candidateChart,
            candidateChartCtx,
            "bar",
            data.chart.candidate_labels || [],
            data.chart.candidate_values || [],
            "rgba(10, 61, 98, 0.8)"
        );

        partyChart = upsertChart(
            partyChart,
            partyChartCtx,
            "pie",
            data.chart.party_labels || [],
            data.chart.party_values || [],
            ["#f39c12", "#1e8449", "#8e44ad", "#0a3d62", "#e74c3c", "#7f8c8d"]
        );

        constituencyChart = upsertChart(
            constituencyChart,
            constituencyChartCtx,
            "doughnut",
            data.chart.constituency_labels || [],
            data.chart.constituency_values || [],
            ["#0a3d62", "#1e8449", "#f39c12", "#e74c3c", "#8e44ad", "#16a085"]
        );
    }

    async function refreshLiveData() {
        if (!liveUrl) {
            return;
        }

        try {
            const response = await fetch(liveUrl, { cache: "no-store" });
            if (!response.ok) {
                return;
            }
            const liveData = await response.json();
            renderDashboard(liveData);
        } catch (_err) {
            // Ignore transient network/UI errors during polling.
        }
    }

    const initialData = JSON.parse(dashboardDataElement.textContent || "{}");
    renderDashboard(initialData);

    setInterval(refreshLiveData, 5000);
})();
