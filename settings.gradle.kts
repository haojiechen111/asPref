pluginManagement {
    repositories {
        google {
            content {
                includeGroupByRegex("com\\.android.*")
                includeGroupByRegex("com\\.google.*")
                includeGroupByRegex("androidx.*")
            }
        }
        mavenCentral()
        gradlePluginPortal()
    }
}
dependencyResolutionManagement {
    repositoriesMode.set(RepositoriesMode.FAIL_ON_PROJECT_REPOS)
    repositories {
        google()
        mavenCentral()
    }
}

// 本仓库是纯 Python/JS 工具集(tools/perf),不含 Android App 模块。
// 原 :app 为空壳模板(无 Activity、无源码),已移除以免误导与无谓的 Gradle 同步开销。
rootProject.name = "asPerfUtils"
 