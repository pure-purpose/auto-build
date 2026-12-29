#pragma once
#include <QElapsedTimer>
#include <QFile>
#include <QImage>
#include <QJsonArray>
#include <QJsonDocument>
#include <QJsonObject>

inline int benchmark() {
    QJsonObject results;
    auto measure = [&](const QString &name, auto workload) {
        const quint64 expected = workload(); // Warm up before collecting samples.
        QJsonArray samples;
        for (int i = 0; i < 7; ++i) {
            QElapsedTimer timer;
            timer.start();
            const quint64 value = workload();
            samples.append(timer.nsecsElapsed() / 1e6);
            if (!value || value != expected) return false;
        }
        results.insert(name, QJsonObject{{"samples_ms", samples}, {"checksum", qint64(expected)}});
        return true;
    };

    QJsonArray rows;
    for (int i = 0; i < 2048; ++i)
        rows.append(QJsonObject{{"id", i}, {"text", QString::number(i) + QStringLiteral(" Qt sample")}});
    const auto input = QJsonDocument(rows).toJson(QJsonDocument::Compact);
    if (!measure("json", [&] {
        quint64 sum = 0;
        for (int i = 0; i < 48; ++i) {
            const auto doc = QJsonDocument::fromJson(input);
            sum += doc.toJson(QJsonDocument::Compact).size();
        }
        return sum;
    })) return 4;

    QImage image(1024, 768, QImage::Format_RGB32);
    for (int y = 0; y < image.height(); ++y)
        for (int x = 0; x < image.width(); ++x)
            image.setPixel(x, y, qRgb(x & 255, y & 255, (x ^ y) & 255));
    if (!measure("scale", [&] {
        quint64 sum = 0;
        for (int i = 0; i < 384; ++i) {
            auto scaled = image.scaled(377 + i % 48, 283, Qt::IgnoreAspectRatio, Qt::SmoothTransformation);
            sum += scaled.pixel(100 + i % 48, 120);
        }
        return sum;
    })) return 5;

    QFile output(QStringLiteral("benchmark.json"));
    const auto bytes = QJsonDocument(results).toJson();
    return output.open(QIODevice::WriteOnly) && output.write(bytes) == bytes.size() ? 0 : 6;
}
