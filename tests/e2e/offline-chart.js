// The production page loads Chart.js from a CDN. Draw its series on the real
// browser canvas without fetching the CDN or adding a test dependency.
globalThis.Chart = class {
    constructor(context, config) {
        this.context = context;
        const { width, height } = context.canvas;
        for (const dataset of config.data.datasets) {
            const values = dataset.data.map(value => typeof value === 'object' ? value?.y : value);
            const finite = values.filter(Number.isFinite);
            if (finite.length < 2) continue;
            const low = Math.min(...finite);
            const range = Math.max(...finite) - low || 1;
            context.beginPath();
            context.strokeStyle = dataset.borderColor || '#38bdf8';
            for (const [index, value] of values.entries()) {
                if (!Number.isFinite(value)) continue;
                const x = 4 + index / (values.length - 1) * (width - 8);
                const y = height - 4 - (value - low) / range * (height - 8);
                context.lineTo(x, y);
            }
            context.stroke();
        }
    }

    destroy() {
        const { width, height } = this.context.canvas;
        this.context.clearRect(0, 0, width, height);
    }
};
