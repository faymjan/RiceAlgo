(function (global) {
    'use strict';

    const KG_PER_MU = 'KG_PER_MU';
    const KG_PER_HA = 'KG_PER_HA';
    const MU_PER_HECTARE = 15;

    function finite(value) {
        if (value === null || value === undefined || value === '' || typeof value === 'boolean') return null;
        const parsed = Number(value);
        return Number.isFinite(parsed) ? parsed : null;
    }

    function normalizeDisplayUnit(value) {
        return String(value || '').toUpperCase() === KG_PER_HA ? KG_PER_HA : KG_PER_MU;
    }

    function unitLabel(unit) {
        return normalizeDisplayUnit(unit) === KG_PER_HA ? '公斤/公顷' : '公斤/亩';
    }

    function convertFromKgMu(value, unit) {
        const parsed = finite(value);
        if (parsed === null) return null;
        return normalizeDisplayUnit(unit) === KG_PER_HA ? parsed * MU_PER_HECTARE : parsed;
    }

    function formatNumber(value) {
        const parsed = finite(value);
        return parsed === null ? '--' : parsed.toFixed(2);
    }

    function formatValue(valueKgMu, displayUnit) {
        const unit = normalizeDisplayUnit(displayUnit);
        const primary = convertFromKgMu(valueKgMu, unit);
        const equivalentUnit = unit === KG_PER_HA ? KG_PER_MU : KG_PER_HA;
        const equivalent = convertFromKgMu(valueKgMu, equivalentUnit);
        return {
            primary: `${formatNumber(primary)} ${unitLabel(unit)}`,
            equivalent: `等价 ${formatNumber(equivalent)} ${unitLabel(equivalentUnit)}`,
        };
    }

    function formatRange(minKgMu, maxKgMu, displayUnit) {
        const unit = normalizeDisplayUnit(displayUnit);
        const primaryMin = convertFromKgMu(minKgMu, unit);
        const primaryMax = convertFromKgMu(maxKgMu, unit);
        const equivalentUnit = unit === KG_PER_HA ? KG_PER_MU : KG_PER_HA;
        const equivalentMin = convertFromKgMu(minKgMu, equivalentUnit);
        const equivalentMax = convertFromKgMu(maxKgMu, equivalentUnit);
        return {
            primary: `${formatNumber(primaryMin)}～${formatNumber(primaryMax)} ${unitLabel(unit)}`,
            equivalent: `等价 ${formatNumber(equivalentMin)}～${formatNumber(equivalentMax)} ${unitLabel(equivalentUnit)}`,
        };
    }

    function normalizeLevels(levels) {
        if (!Array.isArray(levels)) return [];
        const seen = new Set();
        const normalized = [];
        levels.forEach((entry, index) => {
            const objectEntry = entry && typeof entry === 'object';
            const value = finite(objectEntry ? (entry.valueKgMu ?? entry.value) : entry);
            if (value === null) return;
            const key = String(value);
            if (seen.has(key)) return;
            seen.add(key);
            normalized.push({
                valueKgMu: value,
                label: objectEntry && entry.label ? String(entry.label) : '',
                sourceIndex: index,
            });
        });
        const defaultLabels = normalized.length === 3
            ? ['低施', '中施', '高施']
            : normalized.map((_, index) => `档位 ${index + 1}`);
        return normalized.map((entry, index) => ({
            ...entry,
            label: entry.label || defaultLabels[index],
        }));
    }

    function createControlSnapshot(options) {
        const source = options || {};
        const enabled = Boolean(source.enabled);
        const inputMode = enabled
            ? (String(source.inputMode || '').toUpperCase() === 'RELATIVE_PERCENT'
                ? 'RELATIVE_PERCENT'
                : 'ABSOLUTE_RANGE')
            : 'AUTO';
        return {
            enabled,
            inputMode,
            displayUnit: normalizeDisplayUnit(source.displayUnit),
            baseRateKgMu: finite(source.baseRateKgMu),
            minRateKgMu: finite(source.minRateKgMu),
            maxRateKgMu: finite(source.maxRateKgMu),
            lowerAdjustmentPercent: finite(source.lowerAdjustmentPercent),
            upperAdjustmentPercent: finite(source.upperAdjustmentPercent),
        };
    }

    function buildModel(options) {
        const source = options || {};
        const backendControl = source.backendControl && typeof source.backendControl === 'object'
            ? source.backendControl
            : {};
        const requested = backendControl.requested && typeof backendControl.requested === 'object'
            ? backendControl.requested
            : {};
        const snapshot = source.controlSnapshot
            ? createControlSnapshot(source.controlSnapshot)
            : null;
        const backendMode = String(backendControl.mode || source.backendMode || 'AUTO').toUpperCase();
        const inputMode = snapshot
            ? snapshot.inputMode
            : (backendMode === 'USER_RANGE' ? 'ABSOLUTE_RANGE' : 'AUTO');
        const displayUnit = snapshot?.displayUnit || normalizeDisplayUnit(source.displayUnit);
        const actual = source.actual || {};
        const actualMinKgMu = finite(actual.minKgMu ?? actual.min_rate_kg_per_mu ?? actual.min_kg_per_mu);
        const actualMeanKgMu = finite(actual.meanKgMu ?? actual.mean_rate_kg_per_mu ?? actual.mean_kg_per_mu);
        const actualMaxKgMu = finite(actual.maxKgMu ?? actual.max_rate_kg_per_mu ?? actual.max_kg_per_mu);
        const requestedMin = finite(snapshot?.minRateKgMu ?? requested.min_rate_kg_per_mu ?? requested.min_kg_mu);
        const requestedMax = finite(snapshot?.maxRateKgMu ?? requested.max_rate_kg_per_mu ?? requested.max_kg_mu);
        const baseRate = finite(snapshot?.baseRateKgMu);
        const levels = normalizeLevels(source.levels);
        const continuousExecution = Boolean(source.continuousExecution);
        const rawExecutionLevelCount = finite(source.executionLevelCount);
        const executionLevelCount = rawExecutionLevelCount === null
            ? levels.length
            : Math.max(0, Math.trunc(rawExecutionLevelCount));
        const modeLabels = {
            AUTO: '算法自动',
            ABSOLUTE_RANGE: '自定义范围',
            RELATIVE_PERCENT: '相对基准比例',
        };
        return {
            displayUnit,
            inputMode,
            controlLabel: modeLabels[inputMode] || modeLabels.AUTO,
            baseRateKgMu: baseRate,
            requestedMinKgMu: requestedMin,
            requestedMaxKgMu: requestedMax,
            lowerAdjustmentPercent: finite(snapshot?.lowerAdjustmentPercent),
            upperAdjustmentPercent: finite(snapshot?.upperAdjustmentPercent),
            actualMinKgMu,
            actualMeanKgMu,
            actualMaxKgMu,
            levels,
            continuousExecution,
            executionLevelCount,
            internalUnitText: String(source.internalUnitText || '商品肥农学计算以 kg/ha 为主，机器执行层换算为 kg/亩'),
            sourceLabel: String(source.sourceLabel || '最终机器执行处方统计'),
        };
    }

    function appendText(parent, tagName, className, text) {
        const node = document.createElement(tagName);
        if (className) node.className = className;
        node.textContent = text;
        parent.appendChild(node);
        return node;
    }

    function appendDetail(container, label, primary, secondary) {
        const row = appendText(container, 'div', 'fert-result-detail', '');
        appendText(row, 'span', 'fert-result-detail-label', label);
        const value = appendText(row, 'div', 'fert-result-detail-value', primary);
        if (secondary) appendText(value, 'small', '', secondary);
        return row;
    }

    function ensureStyles() {
        if (document.getElementById('fertilizer-result-card-styles')) return;
        const style = document.createElement('style');
        style.id = 'fertilizer-result-card-styles';
        style.textContent = `
            .fert-result-layout{display:grid;grid-template-columns:minmax(0,1.65fr) minmax(360px,.85fr);gap:12px;align-items:stretch;min-height:0}
            .fert-result-layout>#map{min-width:0}
            .fertilizer-result-card{background:linear-gradient(145deg,#f7fbf5,#fff);border:1px solid #d7e8d1;border-radius:14px;padding:16px;margin:0;color:#273326;box-shadow:0 8px 24px rgba(54,96,47,.08);max-height:540px;overflow-y:auto}
            .fert-result-header{display:flex;justify-content:space-between;gap:16px;align-items:flex-start;margin-bottom:13px}
            .fert-result-title{font-size:18px;font-weight:750;color:#2f6f35;line-height:1.3}
            .fert-result-subtitle{font-size:12px;color:#6b7669;margin-top:3px}
            .fert-result-machine-badge{flex:none;border-radius:999px;background:#e8f4e5;color:#2f6f35;padding:5px 9px;font-size:11px;font-weight:700}
            .fert-result-hero{display:grid;grid-template-columns:1.4fr 1fr;gap:10px;margin-bottom:12px}
            .fert-result-metric{background:#fff;border:1px solid #e2ece0;border-radius:10px;padding:12px}
            .fert-result-metric span{display:block;color:#697467;font-size:12px;margin-bottom:4px}
            .fert-result-metric strong{display:block;color:#1f5f2a;font-size:20px;line-height:1.25}
            .fert-result-metric small,.fert-result-detail-value small{display:block;color:#778075;font-size:11px;font-weight:400;margin-top:3px}
            .fert-result-details{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:8px 18px;padding:11px 0;border-top:1px solid #e7eee5;border-bottom:1px solid #e7eee5}
            .fert-result-detail{min-width:0}.fert-result-detail-label{display:block;color:#778075;font-size:11px}.fert-result-detail-value{font-size:13px;font-weight:650;overflow-wrap:anywhere}
            .fert-result-level-title{font-size:12px;color:#697467;margin:12px 0 7px}
            .fert-result-levels{display:flex;gap:8px;flex-wrap:wrap}
            .fert-result-level{background:#eef7eb;border:1px solid #d6e8d1;border-radius:9px;padding:7px 9px;font-size:12px;color:#2d5f33}
            .fert-result-level b{display:block;font-size:14px;margin-top:1px}
            .fert-result-explanation{margin-top:12px;padding:10px 11px;border-radius:9px;background:#f4f6f2;color:#536051;font-size:12px;line-height:1.65}
            .fert-result-source{margin-top:7px;color:#81897f;font-size:10px}
            @media(max-width:1100px){.fert-result-layout{grid-template-columns:1fr}.fertilizer-result-card{max-height:none}}
            @media(max-width:600px){.fertilizer-result-card{padding:13px;margin:10px 0}.fert-result-header{display:block}.fert-result-machine-badge{display:inline-block;margin-top:8px}.fert-result-hero{grid-template-columns:1fr}.fert-result-details{grid-template-columns:1fr}.fert-result-metric strong{font-size:18px}.fert-result-level{flex:1 1 calc(50% - 8px)}}
        `;
        document.head.appendChild(style);
    }

    function render(container, model) {
        if (!container) return null;
        ensureStyles();
        container.innerHTML = '';
        container.classList.add('fertilizer-result-card');
        container.dataset.resultCard = 'final-machine-execution';

        const header = appendText(container, 'div', 'fert-result-header', '');
        const heading = appendText(header, 'div', '', '');
        appendText(heading, 'div', 'fert-result-title', '最终商品肥执行量');
        appendText(heading, 'div', 'fert-result-subtitle', '用于处方图展示与变量施肥农机执行');
        appendText(header, 'span', 'fert-result-machine-badge', '农机单位：公斤/亩');

        const actualRange = formatRange(model.actualMinKgMu, model.actualMaxKgMu, model.displayUnit);
        const actualMean = formatValue(model.actualMeanKgMu, model.displayUnit);
        const hero = appendText(container, 'div', 'fert-result-hero', '');
        const rangeMetric = appendText(hero, 'div', 'fert-result-metric', '');
        rangeMetric.dataset.metric = 'actual-range';
        appendText(rangeMetric, 'span', '', '实际输出范围');
        appendText(rangeMetric, 'strong', '', actualRange.primary);
        appendText(rangeMetric, 'small', '', actualRange.equivalent);
        const meanMetric = appendText(hero, 'div', 'fert-result-metric', '');
        meanMetric.dataset.metric = 'actual-mean';
        appendText(meanMetric, 'span', '', '平均执行量');
        appendText(meanMetric, 'strong', '', actualMean.primary);
        appendText(meanMetric, 'small', '', actualMean.equivalent);

        const details = appendText(container, 'div', 'fert-result-details', '');
        appendDetail(details, '施肥量控制', model.controlLabel, '');
        if (model.baseRateKgMu !== null) {
            const baseline = formatValue(model.baseRateKgMu, model.displayUnit);
            appendDetail(details, '基准施肥量', baseline.primary, baseline.equivalent);
        }
        if (model.inputMode === 'RELATIVE_PERCENT') {
            const down = model.lowerAdjustmentPercent === null ? '--' : formatNumber(model.lowerAdjustmentPercent);
            const up = model.upperAdjustmentPercent === null ? '--' : formatNumber(model.upperAdjustmentPercent);
            appendDetail(details, '调整比例', `最大下调 ${down}% · 最大上调 ${up}%`, '');
        }
        if (model.inputMode !== 'AUTO' && model.requestedMinKgMu !== null && model.requestedMaxKgMu !== null) {
            const allowed = formatRange(model.requestedMinKgMu, model.requestedMaxKgMu, model.displayUnit);
            appendDetail(details, model.inputMode === 'RELATIVE_PERCENT' ? '等价允许范围' : '用户允许范围', allowed.primary, allowed.equivalent);
        }
        appendDetail(details, '算法与执行单位', model.internalUnitText, '处方图与 DJI 农机执行：公斤/亩');

        const executionTitle = model.continuousExecution
            ? `执行方式（连续剂量层${model.executionLevelCount ? `，${model.executionLevelCount} 个唯一执行值` : ''}）`
            : `执行档位（最终机器执行层，共 ${model.executionLevelCount} 档）`;
        appendText(container, 'div', 'fert-result-level-title', executionTitle);
        const levelWrap = appendText(container, 'div', 'fert-result-levels', '');
        if (model.continuousExecution) {
            appendText(levelWrap, 'div', 'fert-result-level', '连续执行量随空间像元变化，不强制归并为固定档位');
        } else {
            model.levels.forEach((entry) => {
                const display = convertFromKgMu(entry.valueKgMu, model.displayUnit);
                const item = appendText(levelWrap, 'div', 'fert-result-level', entry.label);
                item.dataset.levelKgMu = String(entry.valueKgMu);
                appendText(item, 'b', '', `${formatNumber(display)} ${unitLabel(model.displayUnit)}`);
            });
            if (!model.levels.length) appendText(levelWrap, 'div', 'fert-result-level', '当前结果未返回离散执行档位');
        }

        const validNumbers = [model.actualMinKgMu, model.actualMeanKgMu, model.actualMaxKgMu].every(value => value !== null);
        const rangeText = validNumbers ? formatRange(model.actualMinKgMu, model.actualMaxKgMu, KG_PER_MU).primary : '--';
        const meanText = validNumbers ? formatValue(model.actualMeanKgMu, KG_PER_MU).primary : '--';
        const constraintSentence = model.inputMode === 'RELATIVE_PERCENT'
            ? '本次处方已按照用户设定的基准施肥量及上下调整比例进行约束。'
            : (model.inputMode === 'ABSOLUTE_RANGE'
                ? '本次处方已按照用户设定的施肥量范围进行约束。'
                : '本次施肥量由算法自动确定。');
        const executionSentence = model.continuousExecution
            ? '本次结果为连续剂量执行层，执行量随空间像元变化，未人为归并为固定档位。'
            : `本次结果共形成 ${model.executionLevelCount} 个施肥档位。`;
        const explanation = `本次处方以最终商品肥执行量输出，供变量施肥作业使用。算法完成农学计算与空间分区后，结果统一以公斤/亩写入机器处方。本地块实际执行范围为 ${rangeText}，平均执行量为 ${meanText}。${executionSentence}${constraintSentence}`;
        appendText(container, 'div', 'fert-result-explanation', explanation);
        appendText(container, 'div', 'fert-result-source', `统计来源：${model.sourceLabel}；有效像元排除 NoData、NaN 与 Inf。`);
        container.style.display = 'block';
        return model;
    }

    global.FertilizerResultCard = Object.freeze({
        KG_PER_HA,
        KG_PER_MU,
        buildModel,
        createControlSnapshot,
        formatRange,
        formatValue,
        normalizeLevels,
        render,
    });
})(window);
